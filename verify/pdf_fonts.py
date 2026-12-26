"""Compare the EMBEDDED FONT PROGRAMS of two or more PDFs.

The deepest structural test available on these files, and the one hardest to fake.

OpenOffice embeds a SUBSET of each font, containing only the glyphs the document uses. Two exports
of the same document from the same machine therefore share byte-identical subsets for every font
whose glyph coverage did not change -- and differ, in the glyph tables only, where the text did.

For the whitepaper: 6 of 7 font programs are byte-identical between the 3 Oct 2008 draft and the
24 Mar 2009 canonical. The seventh is the body text font, and it differs only in glyf/hmtx/loca
(which glyphs are included), not in cmap/cvt/fpgm/maxp/name/post/prep (the font machinery). Both
carry the same source-font creation timestamp of 1990-08-06.

Usage:  python pdf_fonts.py a.pdf b.pdf [...]
"""
import hashlib, os, re, struct, sys, zlib, datetime
from itertools import combinations, zip_longest

sys.stdout.reconfigure(encoding="utf-8")

# PDF names end at whitespace or a delimiter (PDF 32000-1, 7.3.2 and 7.3.5).
BASE_FONT = rb"/BaseFont[\x00\t\n\f\r ]*/([^\x00\t\n\f\r ()<>\[\]{}/%]+)"


def font_name(raw):
    """Decode PDF name escapes once; display bytes unambiguously (7.3.5)."""
    if re.search(rb"#(?![0-9a-fA-F]{2})", raw):
        raise ValueError(f"invalid PDF name escape: {raw!r}")
    decoded = re.sub(rb"#([0-9a-fA-F]{2})", lambda m: bytes([int(m[1], 16)]), raw)
    if b"\x00" in decoded:
        raise ValueError(f"invalid PDF name escape (NUL): {raw!r}")
    return re.sub(rb"[\x00-\x20\x7f-\xff#()<>\[\]{}/%]",
                  lambda m: b"#%02X" % m[0][0], decoded).decode("ascii")


def font_stream_length(data, header):
    """Read a direct length or find the referenced integer object."""
    length = re.search(rb"/Length\s+(\d+)\b(?:\s+(\d+)\s+R\b)?", header)
    if not length:
        return None
    number, generation = length.groups()
    if generation is None:
        return int(number)
    integer = re.search(
        rb"(?<!\S)" + number + rb"\s+" + generation + rb"\s+obj\s+(\d+)\s+endobj\b", data,
    )
    return int(integer.group(1)) if integer else None


def font_programs(path):
    d = open(path, "rb").read()
    out = {}
    spellings = {}
    different_programs = set()
    for m in re.finditer(BASE_FONT + rb"(.{0,400}?)/FontDescriptor\s+(\d+)\s+0\s+R", d, re.S):
        spelling = m.group(1)
        name = font_name(spelling)
        fdm = re.search(rb"(?<![0-9])" + m.group(3) + rb"\s+0\s+obj(.{0,900}?)endobj", d, re.S)
        if not fdm:
            continue
        ff = re.search(rb"/FontFile2\s+(\d+)\s+0\s+R", fdm.group(1))
        if not ff:
            continue
        om = re.search(rb"(?<![0-9])" + ff.group(1) + rb"\s+0\s+obj(.{0,200}?)stream\r?\n", d, re.S)
        if not om:
            continue
        start = om.end()
        # /Length excludes the optional line ending before endstream.
        length = font_stream_length(d, om.group(1))
        end = start + length if length is not None else -1
        if end == -1 or not d.startswith((b"endstream", b"\nendstream", b"\r\nendstream", b"\rendstream"), end):
            end = d.find(b"endstream", start)
        if end == -1:
            continue
        raw = d[start:end]
        try:
            program = zlib.decompress(raw)
        except Exception:
            program = raw
        name_spellings = spellings.setdefault(name, set())
        name_spellings.add(spelling)
        if name in out and program != out[name]:
            different_programs.add(name)
        # Repeated use of one spelling keeps the last program. Aliases must agree.
        if len(name_spellings) > 1 and name in different_programs:
            raise ValueError(f"conflicting embedded font programs for PDF name {name}")
        out[name] = program
    return out


def tables(prog):
    n = struct.unpack(">H", prog[4:6])[0]
    t = {}
    for i in range(n):
        o = 12 + i * 16
        tag = prog[o:o + 4].decode("latin-1")
        _, off, ln = struct.unpack(">III", prog[o + 4:o + 16])
        t[tag] = prog[off:off + ln]
    return t


def differing_bytes(left, right):
    return sum(a != b for a, b in zip_longest(left, right))


def report_differences(font, inputs):
    if len({program for _, program in inputs}) < 2:
        return

    details = [(label, program, tables(program)) for label, program in inputs]
    for (left, a, a_tables), (right, b, b_tables) in combinations(details, 2):
        if a == b:
            continue
        print(f"\n  {font} ({left} vs {right}): {len(a)} vs {len(b)} bytes, {differing_bytes(a, b)} differing")
        for tag in sorted(a_tables.keys() | b_tables.keys()):
            a_table = a_tables.get(tag, b"")
            b_table = b_tables.get(tag, b"")
            length = str(len(a_table)) if len(a_table) == len(b_table) else f"{len(a_table)}/{len(b_table)}"
            print(f"     {tag:6s} len={length:<7} differing: {differing_bytes(a_table, b_table)}")

    epoch = datetime.datetime(1904, 1, 1)
    for label, _, font_tables in details:
        head = font_tables.get("head", b"")
        if len(head) >= 36:
            created, modified = struct.unpack_from(">qq", head, 20)
            print(
                f"     head created={epoch + datetime.timedelta(seconds=created)}"
                f"  modified={epoch + datetime.timedelta(seconds=modified)}  ({label})"
            )


paths = sys.argv[1:]
if len(paths) < 2:
    print(__doc__); sys.exit(2)
try:
    font_sets = [font_programs(path) for path in paths]
except ValueError as exc:
    print(exc, file=sys.stderr)
    sys.exit(1)
labels = [os.path.basename(path) for path in paths]
if len({label[:20] for label in labels}) < len(labels):
    labels = [f"[{index}] {label}" for index, label in enumerate(labels, 1)]
    for label, path in zip(labels, paths):
        print(f"  {label}: {path}")
    print()

names = sorted(set().union(*font_sets))
print(f"  {'font':34s} " + "".join(f"{label[:20]:>22s}" for label in labels))
print("  " + "-" * (34 + 22 * len(font_sets)))
ident = 0
for f in names:
    row = ""
    progs = []
    for s in font_sets:
        p = s.get(f)
        progs.append(p)
        row += f"{(str(len(p)) + ' ' + hashlib.sha256(p).hexdigest()[:8]) if p else '—':>22s}"
    same = all(p is not None and p == progs[0] for p in progs)
    ident += same
    print(f"  {f[:34]:34s} {row}  {'IDENTICAL' if same else 'differ'}")
print(f"\n  byte-identical font programs: {ident}/{len(names)}")

for name in names:
    inputs = [(label, fonts[name]) for label, fonts in zip(labels, font_sets) if name in fonts]
    report_differences(name, inputs)
