"""Extract text from a PDF that uses subset fonts with PER-FONT ToUnicode CMaps.

The naive approach -- merge every CMap into one dict -- fails, because subset fonts reuse glyph
IDs 1,2,3... independently. Merging makes them collide and the output is a substitution cipher
('purely' -> 'ranTBl'). The fix is to resolve /Font resources to their ToUnicode object, then
follow /Tf switches through the content stream and decode each run with the right table.
"""
import re, sys, zlib

sys.stdout.reconfigure(encoding="utf-8")
PATH = sys.argv[1]
d = open(PATH, "rb").read()

# The closing EOL may be CR or LF. Keep a CR before LF in the captured bytes:
# it can belong to the compressed payload, and zlib accepts it as trailing data
# when the delimiter is CRLF.
STREAM = re.compile(rb"stream\r?\n(.*?)[\r\n]endstream", re.S)


def inflate(b):
    for attempt in (b, b.strip()):
        try:
            return zlib.decompress(attempt)
        except Exception:
            pass
    return None


# ---- 1. index every object: num -> raw body -------------------------------------------------
objs = {}
for m in re.finditer(rb"(\d+)\s+0\s+obj(.*?)endobj", d, re.S):
    objs[int(m.group(1))] = m.group(2)

# objects living inside object streams (PDF 1.5+)
for num, body in list(objs.items()):
    if b"/ObjStm" not in body:
        continue
    sm = STREAM.search(body)
    if not sm:
        continue
    data = inflate(sm.group(1))
    n = re.search(rb"/N\s+(\d+)", body)
    first = re.search(rb"/First\s+(\d+)", body)
    if not (data and n and first):
        continue
    n, first = int(n.group(1)), int(first.group(1))
    header = data[:first].split()
    for i in range(n):
        try:
            onum = int(header[2 * i])
            off = int(header[2 * i + 1])
            end = int(header[2 * i + 3]) + first if 2 * i + 3 < len(header) else len(data)
            objs[onum] = data[first + off:end]
        except Exception:
            pass


def stream_of(num):
    b = objs.get(num, b"")
    m = STREAM.search(b)
    return inflate(m.group(1)) if m else None


# ---- 2. parse one ToUnicode CMap ------------------------------------------------------------
PDF_WHITESPACE = b"\x00\t\n\f\r "
hex_digits = rb"[0-9A-Fa-f" + PDF_WHITESPACE + rb"]+"
hex_string = rb"<(" + hex_digits + rb")>"


def destination_bytes(target):
    if len(target) == 1:
        return bytes([int(target, 16)])
    if len(target) % 2:
        target += b"0"
    return bytes.fromhex(target.decode("ascii"))


def decode_destination(value):
    # Preserve the fallback for malformed single-byte destinations.
    return chr(value[0]) if len(value) == 1 else value.decode("utf-16-be", "replace")


def parse_cmap(raw):
    t = {}
    if not raw:
        return t
    for blk in re.findall(rb"beginbfchar(.*?)endbfchar", raw, re.S):
        for source, target in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", blk):
            t[int(source, 16)] = decode_destination(destination_bytes(target))
    for blk in re.findall(rb"beginbfrange(.*?)endbfrange", raw, re.S):
        for entry in re.finditer(
                rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:<([0-9A-Fa-f]+)>|\[(.*?)\])",
                blk, re.S):
            lower, upper, start, array = entry.groups()
            lo, hi = int(lower, 16), int(upper, 16)
            if array is not None:
                targets = re.findall(rb"<([0-9A-Fa-f]*)>", array)
                for code, target in zip(range(lo, hi + 1), targets):
                    t[code] = decode_destination(destination_bytes(target))
                continue

            # Increment the destination bytes before decoding the full UTF-16BE string.
            first = destination_bytes(start)
            width = len(first)
            initial_value = int.from_bytes(first, "big")
            count = min(hi - lo + 1, 65536, 256 ** width - initial_value)
            for offset in range(count):
                value = (initial_value + offset).to_bytes(width, "big")
                t[lo + offset] = decode_destination(value)
    return t


def code_width(raw):
    """Bytes per character code: 2 when every codespace range is two bytes wide, else 1."""
    sizes = {
        len(low) // 2
        for blk in re.findall(rb"begincodespacerange(.*?)endcodespacerange", raw or b"", re.S)
        for low, _ in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", blk)
    }
    return 2 if sizes == {2} else 1


# ---- 3. font resource name -> its CMap ------------------------------------------------------
fontmaps = {}
codewidths = {}
for num, body in objs.items():
    if b"/Type" not in body or b"/Font" not in body:
        continue
    tu = re.search(rb"/ToUnicode\s+(\d+)\s+0\s+R", body)
    if not tu:
        continue
    cmap = stream_of(int(tu.group(1)))
    if cmap:
        # Compact hex strings before reading both the mappings and the codespace widths.
        cmap = re.sub(hex_string, lambda m: b"<" + m[1].translate(None, PDF_WHITESPACE) + b">", cmap)
    fontmaps[num] = parse_cmap(cmap)
    codewidths[num] = code_width(cmap)

# map /Fn names to font objects.  The /Font value may be an inline dictionary OR an indirect
# reference (/Font 64 0 R) pointing at a dictionary object -- this PDF uses the latter, which is
# why a pattern that only handles the inline form silently resolves nothing.
name_to_obj = {}


def harvest(blob):
    for nm, ref in re.findall(rb"/(\w+)\s+(\d+)\s+0\s+R", blob):
        name_to_obj[nm.decode()] = int(ref)


for num, body in objs.items():
    for fm in re.finditer(rb"/Font\s*<<(.*?)>>", body, re.S):
        harvest(fm.group(1))
    for fr in re.finditer(rb"/Font\s+(\d+)\s+0\s+R", body):
        harvest(objs.get(int(fr.group(1)), b""))

print(f"  fonts with ToUnicode: {len(fontmaps)}   /Fn names resolved: {len(name_to_obj)}")

# ---- 4. walk content streams, honouring /Tf --------------------------------------------------
tokens = (
    rb"/(\w+)\s+[\d.]+\s+Tf"
    rb"|(\[.*?\]\s*TJ|<" + hex_digits + rb">\s*Tj\b)"
    rb"|\((?:[^()\\]|\\.)*\)\s*Tj"
)
hex_or_spacing = hex_string + rb"|(-?\d+)"
out = []
for num, body in objs.items():
    raw = stream_of(num)
    if not raw or b"BT" not in raw:
        continue
    cur, digits = {}, 2
    for tok in re.finditer(tokens, raw, re.S):
        if tok.group(1):
            font = name_to_obj.get(tok.group(1).decode(), -1)
            cur, digits = fontmaps.get(font, {}), 2 * codewidths.get(font, 1)
        elif tok.group(2) is not None:
            s = ""
            for hm in re.finditer(hex_or_spacing, tok.group(2)):
                if hm.group(1):
                    h = hm.group(1).translate(None, PDF_WHITESPACE)
                    # A final lone hex digit is the high nibble of the last byte.
                    if len(h) % 2:
                        h += b"0"
                    for i in range(0, len(h), digits):
                        s += cur.get(int(h[i:i + digits], 16), "")
                elif int(hm.group(2)) < -120:
                    s += " "
            out.append(s)
print(f"  text runs decoded: {len(out)}")
text = re.sub(r"\s+", " ", " ".join(out))
OUT = sys.argv[2] if len(sys.argv) > 2 else "decoded.txt"
open(OUT, "w", encoding="utf-8").write(text)
print(f"  chars: {len(text)}")
print("\n  --- first 700 chars ---")
print("   ", text[:700])
