import contextlib
import io
import runpy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "verify" / "wayback_orig_headers.py"
BITCOIN_ORG_DATE = "Tue, 24 Mar 2009 17:33:15 GMT"
MIRROR_DATE = "Tue, 24 Mar 2009 17:50:18 GMT"


def response_with_date(value):
    return SimpleNamespace(headers={"X-Archive-Orig-Last-Modified": value})


class WaybackWhitepaperTests(unittest.TestCase):
    def run_whitepaper(self, replies):
        status = 0
        with contextlib.ExitStack() as stack:
            stdout = stack.enter_context(io.TextIOWrapper(io.BytesIO(), encoding="utf-8"))
            stack.enter_context(patch.object(sys, "argv", [str(SCRIPT), "--whitepaper"]))
            request = stack.enter_context(patch("urllib.request.urlopen", side_effect=replies))
            stack.enter_context(contextlib.redirect_stdout(stdout))
            try:
                runpy.run_path(str(SCRIPT), run_name="__main__")
            except SystemExit as error:
                status = error.code
            self.assertEqual(request.call_count, 4)
            stdout.flush()
            return status, stdout.buffer.getvalue().decode("utf-8")

    def test_whitepaper_reports_matching_original_dates(self):
        replies = [response_with_date(BITCOIN_ORG_DATE)] + [response_with_date(MIRROR_DATE)] * 3

        status, log = self.run_whitepaper(replies)

        self.assertEqual(status, 0, log)
        self.assertIn("The PDF's own /CreationDate", log)

    def test_whitepaper_reports_an_incomplete_or_inconsistent_check(self):
        for bad_reply in (
            TimeoutError("request timed out"),
            SimpleNamespace(headers={"Last-Modified": MIRROR_DATE}),
            response_with_date("invalid date"),
            response_with_date(BITCOIN_ORG_DATE),
        ):
            with self.subTest(reply=bad_reply):
                replies = [response_with_date(BITCOIN_ORG_DATE)] + [response_with_date(MIRROR_DATE)] * 2
                status, log = self.run_whitepaper([*replies, bad_reply])

                self.assertEqual(status, 1, log)
                self.assertIn("did not reproduce", log)
                self.assertNotIn("The PDF's own /CreationDate", log)
