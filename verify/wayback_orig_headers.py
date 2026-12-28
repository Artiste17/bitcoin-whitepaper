"""Recover the ORIGINAL server's response headers from an Internet Archive capture.

When the Wayback Machine replays a capture with the `id_` modifier, it prefixes the *original*
HTTP response headers with `X-Archive-Orig-`. Among them is **Last-Modified** — which, for a static
file, is the mtime on the serving host's filesystem.

That is the serving host's record of the file's time, not the archive's. It can be recovered from
any capture without downloading the file.

APPLIED TO THE WHITEPAPER, the times match to the second:

    bitcoin.org/bitcoin.pdf, captured 2010-07-04
        X-Archive-Orig-Last-Modified: Tue, 24 Mar 2009 17:33:15 GMT
        X-Archive-Orig-Content-Length: 184292

    the PDF's own /CreationDate: D:20090324113315-06'00'
        = 2009-03-24 11:33:15 at UTC-6
        = 2009-03-24 17:33:15 UTC        <- identical, to the second

    SourceForge mirrors (voxel, surfnet, ufpr), captured 2009-2013
        X-Archive-Orig-Last-Modified: Tue, 24 Mar 2009 17:50:18 GMT   <- 17 minutes later

So the document's internal creation stamp, written by OpenOffice on the author's machine, matches
bitcoin.org's file time to the second, and three SourceForge mirrors report one later time,
seventeen minutes on.

CAVEATS:
  - An upload that keeps file times (scp -p, rsync -t, many FTP clients) carries the uploader's
    mtime to the server, so a server's Last-Modified can repeat the uploader's own clock.
  - Last-Modified reflects the mtime AS OF THE CAPTURE. A file re-uploaded later shows the later
    mtime; this dates the bytes that were served, not necessarily first publication.
  - Not every host sends Last-Modified, and not every capture preserves it. Dynamic pages usually
    have none. Absence is not evidence.
  - `id_` returns the original bytes and headers; the plain form returns the Archive's rewritten
    page. Always use `id_` for this.

Usage:  python wayback_orig_headers.py <timestamp> <original-url> [<timestamp> <url> ...]
        python wayback_orig_headers.py --whitepaper      # check the known set; exits 1 if it cannot be reproduced

A failed custom request also exits with 1 after reporting the other captures.
Invalid arguments exit with 2.
"""
import argparse
import sys
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

sys.stdout.reconfigure(encoding="utf-8")
UA = {"User-Agent": "obl-archive/1.0 (provenance check; github.com/original-bitcoin-laboratory)"}

KNOWN = [
    ("20100704213649", "http://www.bitcoin.org:80/bitcoin.pdf"),
    ("20091128185352", "http://voxel.dl.sourceforge.net:80/project/bitcoin/Research%20Paper/bitcoin.pdf/bitcoin.pdf"),
    ("20110125032851", "http://surfnet.dl.sourceforge.net:80/project/bitcoin/Design%20Paper/bitcoin.pdf/bitcoin.pdf"),
    ("20131008120148", "http://ufpr.dl.sourceforge.net:80/project/bitcoin/Design%20Paper/bitcoin.pdf/bitcoin.pdf"),
]


class HeadRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and req.get_method() == "HEAD":
            # Keep the header probe from becoming a full GET on redirect.
            redirected.method = "HEAD"
        return redirected


parser = argparse.ArgumentParser(description="Read original HTTP headers from Wayback Machine captures.")
parser.add_argument("--whitepaper", action="store_true", help="check the known whitepaper captures (default)")
parser.add_argument("captures", nargs="*", metavar="CAPTURE", help="timestamp and original URL for each capture")
args = parser.parse_args()
if args.whitepaper and args.captures:
    parser.error("--whitepaper cannot be combined with custom captures")
if len(args.captures) % 2:
    parser.error("provide a timestamp and URL for every capture")
pairs = list(zip(args.captures[0::2], args.captures[1::2])) if args.captures else KNOWN
opener = urllib.request.build_opener(HeadRedirectHandler())

print(f"  {'capture':16s} {'orig Last-Modified':34s} {'length':>10s}  url")
print("  " + "-" * 108)
observed_dates = []
for ts, url in pairs:
    req = urllib.request.Request(f"https://web.archive.org/web/{ts}id_/{url}", headers=UA, method="HEAD")
    try:
        with opener.open(req, timeout=90) as response:
            h = response.headers
    except Exception as e:
        print(f"  {ts:16s} {str(e)[:34]:34s} {'—':>10s}  {url[:52]}")
        continue
    lm = h.get("X-Archive-Orig-Last-Modified", "—")
    observed_dates.append(lm)
    cl = h.get("X-Archive-Orig-Content-Length", "—")
    print(f"  {ts:16s} {lm:34s} {cl:>10s}  {url[:52]}")

if pairs is KNOWN:
    pdf_date = datetime(2009, 3, 24, 17, 33, 15, tzinfo=timezone.utc)
    mirror_date = datetime(2009, 3, 24, 17, 50, 18, tzinfo=timezone.utc)
    try:
        dates = [parsedate_to_datetime(value) for value in observed_dates]
    except (TypeError, ValueError):
        dates = []
    if dates != [pdf_date, mirror_date, mirror_date, mirror_date]:
        print("\n  Wayback headers did not reproduce all four expected original Last-Modified dates.")
        raise SystemExit(1)

    print("""
  The PDF's own /CreationDate is D:20090324113315-06'00' = 2009-03-24 17:33:15 UTC.
  The original Last-Modified headers report 17:33:15 UTC for bitcoin.org and
  17:50:18 UTC for all three SourceForge mirrors on the same day.""")
elif len(observed_dates) != len(pairs):
    print("\n  Wayback did not return headers for every requested capture.")
    raise SystemExit(1)
