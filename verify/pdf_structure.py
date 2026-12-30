"""Structural fingerprint of a PDF -- toolchain and document lineage, not content.

These fields record structural observations used in the whitepaper comparisons:

  PDF version / linearization / /ObjStm / /XRef   -> era and generation of the producing tool
  /ID[0] == /ID[1]                                -> byte equality of the last hex file ID pair found
  objects                                       -> indirect object headers at the start of raw lines
  embedded font subset prefixes, IN ORDER         -> same application, same font environment,
                                                     same document lineage

Subset prefixes (BAAAAA, CAAAAA, ...) are assigned sequentially by the producing application as it
embeds each font, so identical prefixes bound to identical faces in identical order is a far
stronger statement than "these files look similar".

Usage:  python pdf_structure.py a.pdf b.pdf [c.pdf ...]
"""
import re, sys, os

sys.stdout.reconfigure(encoding="utf-8")

# Count literal page-type markers in the raw bytes. Comments can separate tokens,
# and a PDF name ends at whitespace or a delimiter.
PAGE_TYPE = re.compile(
    rb"/Type(?:[\x00\t\n\f\r ]|%[^\r\n]*[\r\n])*/Page(?=[\x00\t\n\f\r ()<>\[\]{}/%]|$)"
)

# PDF names end at whitespace or a delimiter (PDF 32000-1, 7.3.2 and 7.3.5).
BASE_FONT = rb"/BaseFont[\x00\t\n\f\r ]*/([^\x00\t\n\f\r ()<>\[\]{}/%]+)"
PDF_WHITESPACE = b"\x00\t\n\f\r "
OPTIONAL_SPACE = rb"[" + PDF_WHITESPACE + rb"]*"
HEX_STRING = rb"<([0-9A-Fa-f" + PDF_WHITESPACE + rb"]*)>"
FILE_ID_PAIR = re.compile(
    rb"/ID" + OPTIONAL_SPACE + rb"\[" + OPTIONAL_SPACE
    + HEX_STRING + OPTIONAL_SPACE + HEX_STRING + OPTIONAL_SPACE + rb"\]"
)

# PDF 32000-1, 7.2 and 7.3.10: whitespace or comments separate the tokens.
OBJECT_SEPARATOR = rb"(?:[" + PDF_WHITESPACE + rb"]|%[^\r\n]*[\r\n])+"
OBJECT_HEADER = re.compile(
    rb"(?:^|[\r\n])[\x00\t\f ]*0*[1-9][0-9]*"
    + OBJECT_SEPARATOR + rb"[0-9]+" + OBJECT_SEPARATOR + rb"obj"
    + rb"(?=[" + PDF_WHITESPACE + rb"()<>\[\]{}/%]|$)"
)


def decode_hex_string(raw):
    """Decode a PDF hexadecimal string (PDF 32000-1, 7.3.4.3)."""
    digits = raw.translate(None, PDF_WHITESPACE)
    if len(digits) % 2:
        digits += b"0"
    return bytes.fromhex(digits.decode("ascii"))


def font_name(raw):
    """Decode PDF name escapes once; display bytes unambiguously (7.3.5)."""
    if re.search(rb"#(?![0-9a-fA-F]{2})", raw):
        raise ValueError(f"invalid PDF name escape: {raw!r}")
    decoded = re.sub(rb"#([0-9a-fA-F]{2})", lambda m: bytes([int(m[1], 16)]), raw)
    if b"\x00" in decoded:
        raise ValueError(f"invalid PDF name escape (NUL): {raw!r}")
    return re.sub(rb"[\x00-\x20\x7f-\xff#()<>\[\]{}/%]",
                  lambda m: b"#%02X" % m[0][0], decoded).decode("ascii")


def probe(path):
    d = open(path, "rb").read()
    ids = FILE_ID_PAIR.findall(d)
    id_equality = "absent"
    if ids:
        # Incremental updates leave the older trailer in the file.
        original_id, current_id = ids[-1]
        id_equality = "yes" if decode_hex_string(original_id) == decode_hex_string(current_id) else "no"
    cd = re.search(rb"/CreationDate\s*\(([^)]*)\)", d)
    return {
        "bytes": len(d),
        "version": d[:8].decode("latin-1", "replace"),
        "linearized": "yes" if b"/Linearized" in d[:2048] else "no",
        "ObjStm (PDF1.5+)": len(re.findall(rb"/ObjStm", d)),
        "XRef stm (1.5+)": len(re.findall(rb"/XRef", d)),
        "ID[0]==ID[1]": id_equality,
        "XMP": "yes" if (b"<?xpacket" in d or b"Adobe XMP" in d) else "no",
        "objects": len(OBJECT_HEADER.findall(d)),
        "pages": len(PAGE_TYPE.findall(d)),
        "CreationDate": cd.group(1).decode("latin-1") if cd else "(compressed)",
        "_fonts": list(dict.fromkeys(font_name(name) for name in re.findall(BASE_FONT, d))),
    }


paths = sys.argv[1:]
if not paths:
    print(__doc__); sys.exit(2)
try:
    rows = [probe(path) for path in paths]
except ValueError as exc:
    print(exc, file=sys.stderr)
    sys.exit(1)
labels = [os.path.basename(path) for path in paths]
if len({label[:24] for label in labels}) < len(labels):
    labels = [f"[{index}] {label}" for index, label in enumerate(labels, 1)]
    for label, path in zip(labels, paths):
        print(f"  {label}: {path}")
    print()

fields = [k for k in rows[0] if not k.startswith("_")]
print(f"  {'field':18s} " + "".join(f"{label[:24]:>26s}" for label in labels))
print("  " + "-" * (18 + 26 * len(rows)))
for f in fields:
    print(f"  {f:18s} " + "".join(f"{str(r[f])[:24]:>26s}" for r in rows))

print("\n  embedded font subsets, in embedding order")
maxn = max(len(r["_fonts"]) for r in rows)
for i in range(maxn):
    print("  " + "".join(f"{(r['_fonts'][i] if i < len(r['_fonts']) else '—')[:30]:>32s}" for r in rows))
sets = [tuple(r["_fonts"]) for r in rows]
print(f"\n  identical font set AND order across all inputs: {len(set(sets)) == 1}")
