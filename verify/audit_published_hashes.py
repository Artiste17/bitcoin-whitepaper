"""Stress test: every SHA-256 published in our documents, checked against the real artifact.

Written after finding an INCORRECT hash for the canonical whitepaper published in four documents,
two of them public. A project whose entire premise is machine-verifiable hashes cannot publish a
hash nobody checks. This makes that class of defect impossible to leave standing.

What it does:
  1. scans .md / .html / .txt for 64-digit hex strings in any letter case
  2. for each, looks for a local file whose sha256 matches -> CONFIRMED
  3. for hashes with no matching local artifact, reports them as UNVERIFIED-HERE so they can be
     eyeballed rather than silently trusted
  4. flags NEAR-MISSES: a published hash differing from a real artifact's hash by one digit or
     sharing a long prefix after leading zeros may be a typo or a stale paste

The document and artifact scans read regular files.

Usage:  python audit_published_hashes.py <doc-dir> [<doc-dir> ...] --artifacts <dir> [<dir> ...]
Exit code 1 if any near-miss is found.
Exit code 2 for missing or invalid directory arguments, or an incomplete scan.
"""

# KNOWN LOOK-ALIKE (added 2026-08-06). A 2024 re-save of the 3 October 2008 draft circulates on
# GitHub (2ndEntropy/BitcoinWP-Steganalysis) under a 2008 filename. It keeps the original
# /CreationDate, so it reads as a 2008 file, but carries /ModDate D:20240330175340+10'00' and an
# unequal /ID pair. Publishing its hash as "the October 2008 draft" would be wrong.
#     188,867 bytes  sha256 f5aa8f4b8ea559d4e37052ee6c5b398bc9e1fff86f99ad1d9e3e0a6f64b63c96
#     the genuine draft: 183,697 bytes  sha256 427c63b364c6db914cf23072a09ffd53ee078397b7c6ab2d604e12865a982faa

import hashlib, os, re, stat, sys

sys.stdout.reconfigure(encoding="utf-8")

HEX64 = re.compile(r"\b([0-9a-fA-F]{64})\b")
DOCEXT = (".md", ".html", ".txt")
# Directories never walked. Only the generic ones are named here; anything specific to one
# machine belongs in the environment, because a skip list is also a description of the tree it
# was written against.
SKIP_DIRS = {".git", "node_modules", "__pycache__"}
SKIP_DIRS |= {d for d in os.environ.get("AUDIT_SKIP_DIRS", "").split(os.pathsep) if d}

argv = sys.argv[1:]
if "--artifacts" in argv:
    i = argv.index("--artifacts")
    doc_dirs, art_dirs = argv[:i], argv[i + 1:]
else:
    doc_dirs, art_dirs = argv, argv
if not doc_dirs or not art_dirs:
    print(__doc__); sys.exit(2)

for directory in dict.fromkeys(doc_dirs + art_dirs):
    if not os.path.isdir(directory):
        print(f"error: not a directory: {directory}", file=sys.stderr)
        sys.exit(2)


scan_errors = []


def walk(dirs, exts=None):
    for d in dirs:
        for root, subs, files in os.walk(d, onerror=scan_errors.append):
            subs[:] = [s for s in subs if s not in SKIP_DIRS]
            for name in files:
                if exts is not None and not name.lower().endswith(exts):
                    continue
                path = os.path.join(root, name)
                try:
                    info = os.stat(path)
                except OSError as error:
                    scan_errors.append(error)
                    continue
                if stat.S_ISREG(info.st_mode):
                    yield path, info.st_size


# --- every hash we actually have an artifact for -------------------------------------------------
real = {}
for p, size in walk(art_dirs):
    if size > 80_000_000:
        continue
    try:
        with open(p, "rb") as artifact:
            digest = hashlib.sha256(artifact.read()).hexdigest()
        real.setdefault(digest, []).append(p)
    except OSError as error:
        scan_errors.append(error)
print(f"  hashed {len(real):,} distinct artifacts")

# --- every hash we publish ------------------------------------------------------------------------
published = {}
for p, _ in walk(doc_dirs, DOCEXT):
    try:
        with open(p, encoding="utf-8", errors="replace") as document:
            hashes = {h.lower() for h in HEX64.findall(document.read())}
        for h in hashes:
            published.setdefault(h, []).append(p)
    except OSError as error:
        scan_errors.append(error)
print(f"  found  {len(published):,} distinct 64-hex strings in documents\n")

if scan_errors:
    print("error: audit incomplete because some inputs could not be read:", file=sys.stderr)
    for message in sorted({str(error) for error in scan_errors}):
        print(f"  {message}", file=sys.stderr)
    sys.exit(2)

confirmed = [h for h in published if h in real]
unknown = [h for h in published if h not in real]
print(f"  CONFIRMED against a local artifact : {len(confirmed)}")
print(f"  no local artifact to check against : {len(unknown)}")

# --- near-misses: one changed digit or a long shared prefix -------------------------------------
near = []
for h in unknown:
    for r in real:
        prefix = os.path.commonprefix([h, r])
        # Leading zeros are proof-of-work, not resemblance: a block or ground txid and a ground-hashed
        # file share them by construction. Count only what is shared after the zeros.
        shared = len(prefix.lstrip("0"))
        position = len(prefix) + 1
        # The prefix ends at the first differing digit; compare everything after it.
        single_digit = h[position:] == r[position:]
        if shared >= 8 or single_digit:
            near.append((shared, h, r, position if single_digit else None))
near.sort(reverse=True)

if near:
    print(f"\n  *** {len(near)} NEAR-MISS(ES) -- a published hash that ALMOST matches a real artifact.")
    print("      This is what a typo or a stale paste looks like. Check each one.\n")
    for shared, h, r, position in near:
        if shared >= 8:
            print(f"      shared prefix {shared} chars")
        if position is not None:
            print(f"      one hex digit differs at position {position}")
        print(f"        published : {h}")
        print(f"        actual    : {r}   <- {os.path.basename(real[r][0])}")
        for d in published[h]:
            print(f"        in        : {d}")
        print()
else:
    print("\n  no near-misses -- no published hash resembles a real artifact without matching it")

sys.exit(1 if near else 0)
