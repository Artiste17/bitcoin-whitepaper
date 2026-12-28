"""Third-approach PDF text extraction: per-font ToUnicode resolution.

WHY THIS EXISTS. Two earlier extractors failed on the same class of document for two DIFFERENT
reasons, and each failure nearly produced a false negative:

  1. A naive "pull the literal strings" pass on a long, DocuSign-stamped PDF returned 41,957
     characters of envelope stamps and page numbers. Searching it for a short label known to be
     in the body gave ZERO hits. The conclusion "it is not there" was one step away -- and
     it would have been wrong. That body was HEX-encoded: 35,868 hex tokens against 356 literal
     strings.

  2. `pdf_text.py`, written to fix case 1, returned ONE CHARACTER on a second, larger PDF. Also not a
     data problem: that file has 425 inflatable streams, 199 of them carrying Tj/TJ operators,
     457 font references and 27 ToUnicode CMaps.

The lesson both times is the same. A PDF does not store "the text" in one place or one encoding.
It stores glyph codes plus a per-font map from those codes to Unicode. Skip the map and you get
either nothing or a substitution cipher. (On the 3 October 2008 draft, merging CMaps across fonts
instead of resolving them per font turned the word "purely" into "ranTBl". That artifact is what
taught this project to resolve fonts individually.)

So this extractor does the whole job:
  - expands EVERY stream, including object streams (/ObjStm), which hold objects in PDF 1.5+
  - resolves the font -> /ToUnicode chain per font object
  - parses bfchar and bfrange CMap sections, including the [dst dst dst] array form
  - decodes BOTH literal (...) and hex <...> strings, tracking the current font via Tf
  - handles Identity-H / Type0 two-byte codes separately from single-byte simple fonts
  - falls back to raw bytes when a font carries no ToUnicode, rather than dropping the text

Deliberately dependency-free: this project's tools must still run in twenty years from a bare
Python, not from whatever PDF library happens to be fashionable then.

Usage:  python pdf_text_deep.py <file.pdf> [--search TERM ...] [--out out.txt]
"""
import re
import sys
import zlib
import argparse

sys.stdout.reconfigure(encoding="utf-8")


def inflate(raw):
    """Flate streams in the wild have stray leading whitespace; try the usual offsets."""
    for attempt in (raw, raw.lstrip(b"\r\n"), raw[1:], raw[2:]):
        try:
            return zlib.decompress(attempt)
        except Exception:
            pass
    try:
        return zlib.decompressobj().decompress(raw)
    except Exception:
        return None


def objects(data):
    """obj number -> (header bytes, decoded stream bytes or None), including objects in /ObjStm."""
    out = {}
    for m in re.finditer(rb"(\d+)\s+(\d+)\s+obj\b", data):
        num = int(m.group(1))
        end = data.find(b"endobj", m.end())
        body = data[m.end():end if end != -1 else len(data)]
        sm = re.search(rb"stream\r?\n", body)
        head = body[:sm.start()] if sm else body
        blob = None
        if sm:
            se = body.find(b"endstream", sm.end())
            raw = body[sm.end():se if se != -1 else len(body)]
            blob = inflate(raw) if b"FlateDecode" in head else raw
        out[num] = (head, blob)

    # PDF 1.5+ hides most objects inside object streams: /N objects, offsets in a leading table
    for num, (head, blob) in list(out.items()):
        if b"/ObjStm" not in head or not blob:
            continue
        n = re.search(rb"/N\s+(\d+)", head)
        first = re.search(rb"/First\s+(\d+)", head)
        if not (n and first):
            continue
        n, first = int(n.group(1)), int(first.group(1))
        nums = re.findall(rb"(\d+)\s+(\d+)", blob[:first])[:n]
        for i, (onum, off) in enumerate(nums):
            onum, off = int(onum), int(off)
            nxt = int(nums[i + 1][1]) if i + 1 < len(nums) else len(blob) - first
            out.setdefault(onum, (blob[first + off:first + nxt], None))
    return out


def utf16(h):
    """CMap destinations are UTF-16BE hex; single bytes appear in malformed files."""
    try:
        b = bytes.fromhex(h.decode())
    except Exception:
        return ""
    if len(b) >= 2:
        return b.decode("utf-16-be", "replace")
    return chr(b[0]) if b else ""


def parse_cmap(txt):
    """ToUnicode CMap -> {glyph code: str}. Handles bfchar and both bfrange forms."""
    # Compact hex strings without changing whitespace between CMap tokens.
    whitespace = b"\x00\t\n\f\r "
    hex_string = rb"<([0-9A-Fa-f" + whitespace + rb"]+)>"
    txt = re.sub(hex_string, lambda m: b"<" + m[1].translate(None, whitespace) + b">", txt)
    cmap = {}
    for blk in re.findall(rb"beginbfchar(.*?)endbfchar", txt, re.S):
        for src, dst in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]*)>", blk):
            cmap[int(src, 16)] = utf16(dst)
    for blk in re.findall(rb"beginbfrange(.*?)endbfrange", txt, re.S):
        # Consume each destination array as part of its range.
        for entry in re.finditer(
                rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:<([0-9A-Fa-f]*)>|\[(.*?)\])",
                blk, re.S):
            lo, hi, dst, arr = entry.groups()
            lo_i, hi_i = int(lo, 16), int(hi, 16)
            if arr is not None:
                for offset, value in enumerate(re.findall(rb"<([0-9A-Fa-f]*)>", arr)):
                    cmap[lo_i + offset] = utf16(value)
                continue
            if not dst:
                continue
            if len(dst) % 2:
                dst += b"0"
            code = bytearray(bytes.fromhex(dst.decode()))
            # ToUnicode ranges increment only the final byte of the UTF-16BE string. Past 0xFF the
            # result is undefined (PDF 32000-1, 9.10.3); like pdf.js, carry once into the byte before.
            for offset in range(min(hi_i - lo_i + 1, 65536)):
                cmap[lo_i + offset] = utf16(code.hex().encode("ascii"))
                if code[-1] < 0xFF:
                    code[-1] += 1
                elif len(code) >= 2 and code[-2] < 0xFF:
                    code[-2] += 1
                    code[-1] = 0
                else:
                    break
    return cmap


def unescape(s):
    """Decode PDF literal string bytes (PDF 32000-1, 7.3.4.2)."""
    esc = {b"n": 10, b"r": 13, b"t": 9, b"b": 8, b"f": 12, b"(": 40, b")": 41, b"\\": 92}
    out, i = bytearray(), 0
    while i < len(s):
        c = s[i:i + 1]
        if c == b"\\" and i + 1 < len(s):
            nxt = s[i + 1:i + 2]
            if nxt in (b"\r", b"\n"):
                i += 3 if s[i + 1:i + 3] == b"\r\n" else 2
                continue
            if nxt in esc:
                out.append(esc[nxt])
                i += 2
                continue
            octm = re.match(rb"[0-7]{1,3}", s[i + 1:i + 4])
            if octm:
                out.append(int(octm.group(), 8) & 0xFF)
                i += 1 + len(octm.group())
                continue
            # An unrecognized escape discards only the backslash.
            i += 1
            continue
        if c == b"\r":
            # An unescaped EOL is a single LF before the font mapping.
            out.append(10)
            i += 2 if s[i + 1:i + 2] == b"\n" else 1
            continue
        out.append(s[i])
        i += 1
    return bytes(out)


def decode(raw, cmap, two_byte):
    if not cmap:
        # No ToUnicode map: keep the raw bytes as Latin-1, except control codes other than tab and
        # line breaks. Those are glyph codes, not text: a TeX symbol font's minus sign is byte 0.
        return "".join(chr(b) for b in raw if (b >= 32 and b != 127) or b in (9, 10, 13))
    if two_byte:
        return "".join(cmap.get(int.from_bytes(raw[i:i + 2], "big"), "")
                       for i in range(0, len(raw) - 1, 2))
    return "".join(cmap.get(b, chr(b) if 32 <= b < 127 else "") for b in raw)


PDF_SPACE = rb"[\x00\t\n\f\r ]"
PDF_TOKEN_END = rb"(?=$|[\x00\t\n\f\r ()<>\[\]{}/%])"
FONT_DESCRIPTOR = re.compile(rb"/Type" + PDF_SPACE + rb"*/FontDescriptor" + PDF_TOKEN_END)
FONT_PROGRAM = re.compile(
    rb"/FontFile[23]?" + PDF_SPACE + rb"+(\d+)" + PDF_SPACE + rb"+\d+" + PDF_SPACE + rb"+R" + PDF_TOKEN_END
)

TOKENS = (rb"/(\w+)\s+[\d.-]+\s+Tf"
          rb"|\((?:[^()\\]|\\[\s\S])*\)"
          rb"|<([0-9A-Fa-f\s]+)>"
          rb"|\bTd\b|\bTD\b"
          # T* ends in punctuation. Match PDF token boundaries and leave names such as /T* alone.
          rb"|(?<![^\x00\t\n\f\r ()<>\[\]{}])T\*(?=$|[\x00\t\n\f\r ()<>\[\]{}/%])")


def extract(path):
    data = open(path, "rb").read()
    objs = objects(data)

    cmaps, wide = {}, {}
    for num, (head, _blob) in objs.items():
        if b"/ToUnicode" not in head:
            continue
        tu = re.search(rb"/ToUnicode\s+(\d+)\s+\d+\s+R", head)
        if not tu:
            continue
        ref = int(tu.group(1))
        if ref in objs and objs[ref][1]:
            cmaps[num] = parse_cmap(objs[ref][1])
            wide[num] = b"/Type0" in head or b"Identity-H" in head

    # resource name (/F13) -> font object number, gathered from every /Resources /Font dict
    resmap = {}
    for _num, (head, _blob) in objs.items():
        for name, ref in re.findall(rb"/(\w+)\s+(\d+)\s+0\s+R", head):
            if int(ref) in cmaps:
                resmap[name] = int(ref)

    # Binary font programs can contain bytes that look like PDF text operators.
    font_programs = set()
    for head, _blob in objs.values():
        if FONT_DESCRIPTOR.search(head):
            font_programs.update(int(ref) for ref in FONT_PROGRAM.findall(head))

    chunks = []
    for num, (_head, blob) in objs.items():
        if num in font_programs or not blob or (b"Tj" not in blob and b"TJ" not in blob):
            continue
        cur = None
        for m in re.finditer(TOKENS, blob):
            tok = m.group(0)
            if tok.endswith(b"Tf"):
                cur = resmap.get(m.group(1))
            elif tok.startswith(b"("):
                chunks.append(decode(unescape(tok[1:-1]), cmaps.get(cur, {}), wide.get(cur)))
            elif tok.startswith(b"<"):
                h = re.sub(rb"\s", b"", m.group(2))
                if len(h) % 2:
                    h += b"0"
                try:
                    chunks.append(decode(bytes.fromhex(h.decode()), cmaps.get(cur, {}),
                                         wide.get(cur)))
                except Exception:
                    pass
            else:
                chunks.append("\n")
    return "".join(chunks), len(objs), len(cmaps)


ap = argparse.ArgumentParser()
ap.add_argument("pdf")
ap.add_argument("--search", nargs="*", default=[])
ap.add_argument("--out")
a = ap.parse_args()

text, nobj, ncmap = extract(a.pdf)
print("  " + a.pdf.replace("\\", "/").split("/")[-1])
print(f"  objects {nobj}   fonts with ToUnicode {ncmap}   extracted {len(text):,} chars")
if a.out:
    with open(a.out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(f"  written -> {a.out}")
for term in a.search:
    hits = [mm.start() for mm in re.finditer(re.escape(term), text, re.I)]
    print(f"\n  '{term}': {len(hits)} hits")
    for h in hits[:6]:
        print("     ..." + re.sub(r"\s+", " ", text[max(0, h - 170):h + 240]) + "...")
