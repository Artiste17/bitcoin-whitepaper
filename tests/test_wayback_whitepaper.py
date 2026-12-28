import contextlib
import io
import runpy
import sys
import unittest
import urllib.request
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.response import addinfourl


SCRIPT = Path(__file__).resolve().parents[1] / "verify" / "wayback_orig_headers.py"
BITCOIN_ORG_DATE = "Tue, 24 Mar 2009 17:33:15 GMT"
MIRROR_DATE = "Tue, 24 Mar 2009 17:50:18 GMT"


def response_with_headers(headers):
    return contextlib.nullcontext(SimpleNamespace(headers=headers))


def response_with_date(value):
    return response_with_headers({"X-Archive-Orig-Last-Modified": value})


class WaybackHeaderTests(unittest.TestCase):
    def run_check(self, args, replies):
        status = 0
        with contextlib.ExitStack() as stack:
            stdout = stack.enter_context(io.TextIOWrapper(io.BytesIO(), encoding="utf-8"))
            stack.enter_context(patch.object(sys, "argv", [str(SCRIPT), *args]))
            request = stack.enter_context(patch("urllib.request.OpenerDirector.open", side_effect=replies))
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stderr = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            try:
                runpy.run_path(str(SCRIPT), run_name="__main__")
            except SystemExit as error:
                status = error.code
            self.assertEqual(request.call_count, len(replies))
            stdout.flush()
            return status, stdout.buffer.getvalue().decode("utf-8"), stderr.getvalue()

    def test_whitepaper_reports_matching_original_dates(self):
        replies = [response_with_date(BITCOIN_ORG_DATE)] + [response_with_date(MIRROR_DATE)] * 3

        for args in ([], ["--whitepaper"]):
            with self.subTest(args=args):
                status, log, _ = self.run_check(args, replies)

                self.assertEqual(status, 0, log)
                self.assertIn("The PDF's own /CreationDate", log)

    def test_whitepaper_reports_an_incomplete_or_inconsistent_check(self):
        for bad_reply in (
            TimeoutError("request timed out"),
            response_with_headers({"Last-Modified": MIRROR_DATE}),
            response_with_date("invalid date"),
            response_with_date(BITCOIN_ORG_DATE),
        ):
            with self.subTest(reply=bad_reply):
                replies = [response_with_date(BITCOIN_ORG_DATE)] + [response_with_date(MIRROR_DATE)] * 2
                status, log, _ = self.run_check(["--whitepaper"], [*replies, bad_reply])

                self.assertEqual(status, 1, log)
                self.assertIn("did not reproduce", log)
                self.assertNotIn("The PDF's own /CreationDate", log)

    def test_custom_check_rejects_an_unpaired_timestamp(self):
        for args in (
            ["20200101000000"],
            ["20200101000000", "https://example.test/one.pdf", "20200202000000"],
        ):
            with self.subTest(args=args):
                status, _, error = self.run_check(args, [])

                self.assertEqual(status, 2, error)
                self.assertIn("provide a timestamp and URL", error)

    def test_whitepaper_option_rejects_custom_captures(self):
        args = ["--whitepaper", "20200101000000", "https://example.test/one.pdf"]
        status, _, error = self.run_check(args, [])

        self.assertEqual(status, 2, error)
        self.assertIn("--whitepaper cannot be combined", error)

    def test_custom_check_reports_each_capture_and_fails_if_a_request_fails(self):
        args = [
            "20200101000000", "https://example.test/one.pdf",
            "20200202000000", "https://example.test/two.pdf",
        ]
        replies = [TimeoutError("request timed out"), response_with_date(BITCOIN_ORG_DATE)]

        status, log, _ = self.run_check(args, replies)

        self.assertEqual(status, 1, log)
        self.assertIn("request timed out", log)
        self.assertIn(BITCOIN_ORG_DATE, log)

    def test_custom_check_reports_available_headers_without_a_date(self):
        response = response_with_headers({"X-Archive-Orig-Content-Length": "123"})
        args = ["20200101000000", "https://example.test/one.pdf"]

        status, log, _ = self.run_check(args, [response])

        self.assertEqual(status, 0, log)
        self.assertIn("123", log)

    def test_wayback_redirect_keeps_the_request_headers_only(self):
        origin = "https://example.test/one.pdf"
        requested = f"https://web.archive.org/web/20200101000000id_/{origin}"
        redirected = f"{requested}?download=1"
        requests = []

        def replay(_handler, request):
            requests.append((request.full_url, request.get_method()))
            headers = Message()
            if request.full_url == requested:
                status = 302
                headers["Location"] = redirected
            else:
                status = 200
                headers["X-Archive-Orig-Last-Modified"] = BITCOIN_ORG_DATE
            response = addinfourl(io.BytesIO(), headers, request.full_url, status)
            response.msg = ""
            return response

        args = [str(SCRIPT), "20200101000000", origin]
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(sys, "argv", args))
            stack.enter_context(patch.object(urllib.request.HTTPSHandler, "https_open", replay))
            stdout = stack.enter_context(io.TextIOWrapper(io.BytesIO(), encoding="utf-8"))
            stack.enter_context(contextlib.redirect_stdout(stdout))
            runpy.run_path(str(SCRIPT), run_name="__main__")
            stdout.flush()
            log = stdout.buffer.getvalue().decode("utf-8")

        self.assertEqual(requests, [(requested, "HEAD"), (redirected, "HEAD")])
        self.assertIn(BITCOIN_ORG_DATE, log)
