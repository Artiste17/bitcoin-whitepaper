import contextlib
import hashlib
import io
import json
import runpy
import struct
import sys
import tempfile
import unittest
import warnings
from binascii import crc32
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


VERIFY = Path(__file__).resolve().parents[1] / "verify"
CHAIN_API = "https://blockstream.info/api/tx/"
FIRST_TX = "54e48e5f5c656b26c3bca14a8c95aa583d07ebe84dde3b7dd4a78f4e4186e713"
SECOND_TX = "00000000000ad99639585eb5fb0dc0bb093575719ecd78cfede972637b65de07"
CANONICAL_SHA256 = "b1674191a88ec5cdd733e4240a81803105dc412d6c6708d53ab94fc248f4f553"
PDF = b"%PDF-1.5\n% synthetic test data\n" + b"x" * 40 + b"\n%%EOF\n"
INSERTED_LINE = b"% fixture comment\n"
STATUS = {"block_time": 1700000000, "block_height": 1000}


def first_transaction(payload, *, declared_size=None, checksum=None):
    header = struct.pack(
        "<II",
        len(payload) if declared_size is None else declared_size,
        crc32(payload) if checksum is None else checksum,
    )
    padded = (header + payload).ljust(98, b"\0")
    first, tail = padded[:65], padded[65:]
    return {
        "status": STATUS,
        "vout": [
            {"scriptpubkey_asm": f"OP_RETURN OP_PUSHBYTES_33 {'00' * 33}"},
            {"scriptpubkey_asm": f"OP_PUSHNUM_1 OP_PUSHBYTES_65 {first.hex()} OP_PUSHNUM_1 OP_CHECKMULTISIG"},
            {"scriptpubkey_asm": f"OP_PUSHNUM_1 OP_PUSHBYTES_33 {tail.hex()} OP_PUSHNUM_1 OP_CHECKMULTISIG"},
        ],
    }


def second_transaction(payload, *, declared_size=None):
    length = len(payload) if declared_size is None else declared_size
    script = b"\x6a\x4e" + struct.pack("<I", length) + payload
    return {
        "status": STATUS,
        "vout": [
            {"scriptpubkey": b"\x6a\x04test".hex()},
            {"scriptpubkey": script.hex()},
            {"scriptpubkey": "51"},
        ],
    }


def accept_fixture_digest(payload):
    """Treat exactly the synthetic reference bytes as canonical in a positive control."""
    sha256 = hashlib.sha256

    def digest(data):
        if data == payload:
            return SimpleNamespace(hexdigest=lambda: CANONICAL_SHA256)
        return sha256(data)

    return patch("hashlib.sha256", side_effect=digest)


class NetworkVerifiers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name) / "carved.pdf"

    def run_script(self, name, response, url, *args, method="GET",
                   request_target="urllib.request.urlopen"):
        script = str(VERIFY / name)
        code = None
        with contextlib.ExitStack() as stack:
            stdout = stack.enter_context(io.TextIOWrapper(io.BytesIO(), encoding="utf-8"))
            stack.enter_context(patch.object(sys, "argv", [script, *(str(arg) for arg in args)]))
            urlopen = stack.enter_context(patch(request_target, return_value=response))
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(warnings.catch_warnings())
            warnings.filterwarnings(
                "ignore", message="unclosed file", category=ResourceWarning, module="__main__",
            )
            try:
                runpy.run_path(script, run_name="__main__")
            except SystemExit as error:
                code = error.code
            stdout.flush()
            log = stdout.buffer.getvalue().decode("utf-8")
        urlopen.assert_called_once()
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, url)
        self.assertEqual(request.get_method(), method)
        return code, log

    def run_json(self, name, transaction, url, *args):
        with io.BytesIO(json.dumps(transaction).encode("utf-8")) as response:
            return self.run_script(name, response, url, *args)

    def test_first_carve_preserves_tail_and_excludes_padding(self):
        with accept_fixture_digest(PDF):
            code, log = self.run_json(
                "whitepaper_from_chain.py", first_transaction(PDF), CHAIN_API + FIRST_TX, self.output,
            )
        self.assertEqual(code, 0, log)
        self.assertEqual(self.output.read_bytes(), PDF)
        self.assertIn("data pushes 2, 98 bytes carved", log)
        self.assertIn("the canonical whitepaper, intact", log)

    def test_first_carve_reports_crc_and_canonical_hash_failures_separately(self):
        for checksum, message in (
            (crc32(PDF), "CARVE IS SOUND AND THE FILE DIFFERS"),
            (crc32(PDF) ^ 1, "CARVE OR TRANSPORT IS BROKEN"),
        ):
            with self.subTest(checksum=checksum):
                code, log = self.run_json(
                    "whitepaper_from_chain.py", first_transaction(PDF, checksum=checksum),
                    CHAIN_API + FIRST_TX, self.output,
                )
                self.assertEqual(code, 1, log)
                self.assertIn(message, log)

    def test_first_carve_rejects_a_truncated_payload(self):
        code, _ = self.run_json(
            "whitepaper_from_chain.py", first_transaction(PDF, declared_size=120),
            CHAIN_API + FIRST_TX, self.output,
        )
        self.assertIn("header declares 120 bytes but only 90 were carved", code)
        self.assertFalse(self.output.exists())

    def test_second_carve_recovers_the_reference_by_removing_one_line(self):
        payload = PDF.replace(b"%%EOF", INSERTED_LINE + b"%%EOF", 1)
        with accept_fixture_digest(PDF):
            code, log = self.run_json(
                "whitepaper_from_chain_2026.py", second_transaction(payload),
                CHAIN_API + SECOND_TX, self.output,
            )
        self.assertEqual(code, 0, log)
        self.assertEqual(self.output.read_bytes(), payload)
        self.assertIn(f"inserted line before %%EOF: {INSERTED_LINE!r}", log)
        self.assertIn("without that line:", log)

    def test_second_carve_rejects_a_mismatched_push_length(self):
        with self.assertRaisesRegex(AssertionError, "push length does not match the script"):
            self.run_json(
                "whitepaper_from_chain_2026.py", second_transaction(PDF, declared_size=len(PDF) + 1),
                CHAIN_API + SECOND_TX, self.output,
            )
        self.assertFalse(self.output.exists())

    def test_sourceforge_renders_monthly_totals_from_the_json_fixture(self):
        fixture = {
            "stats_updated": "2020-01-01",
            "total": 100,
            "downloads": [["2008-11-01", 0], ["2008-12-01", 7], ["2009-01-01", 93]],
        }
        code, log = self.run_json(
            "sourceforge_download_stats.py", fixture,
            "https://sourceforge.net/projects/bitcoin/files/stats/json"
            "?start_date=2008-11-09&end_date=2010-06-30",
        )
        self.assertIsNone(code)
        self.assertRegex(log, r"total\s+100")
        self.assertRegex(log, r"2008-11\s+0")
        self.assertIn("December 2008: 7", log)

    def test_sourceforge_keeps_bitcoin_notes_out_of_other_projects(self):
        fixture = {"total": 7, "downloads": [["2008-12-01", 7]]}
        for project in ("bitcoin", "other-project"):
            with self.subTest(project=project):
                code, log = self.run_json(
                    "sourceforge_download_stats.py", fixture,
                    f"https://sourceforge.net/projects/{project}/files/stats/json"
                    "?start_date=2008-11-09&end_date=2010-06-30",
                    project,
                )
                self.assertIsNone(code)
                self.assertIn("December 2008: 7", log)
                self.assertEqual("the whitepaper" in log, project == "bitcoin")

    def test_sourceforge_renders_daily_and_weekly_bucket_dates(self):
        for period, heading in (("daily", "day"), ("weekly", "week of")):
            with self.subTest(period=period):
                fixture = {
                    "period": period,
                    "total": 7,
                    "downloads": [["2008-12-08 00:00:00", 2], ["2008-12-15 00:00:00", 5]],
                }
                code, log = self.run_json(
                    "sourceforge_download_stats.py", fixture,
                    "https://sourceforge.net/projects/bitcoin/files/stats/json"
                    "?start_date=2008-12-08&end_date=2008-12-21",
                    "bitcoin", "2008-12-08", "2008-12-21",
                )
                self.assertIsNone(code)
                self.assertRegex(log, rf"{heading}\s+downloads")
                self.assertRegex(log, r"2008-12-08\s+2")
                self.assertRegex(log, r"2008-12-15\s+5")
                self.assertNotIn("December 2008:", log)

    def test_sourceforge_labels_the_effective_window_and_omits_a_partial_month_summary(self):
        fixture = {
            "period": "monthly",
            "start_date": "2008-12-01 00:00:00",
            "end_date": "2008-12-15 00:00:00",
            "total": 2,
            "downloads": [["2008-12-01", 2]],
        }
        code, log = self.run_json(
            "sourceforge_download_stats.py", fixture,
            "https://sourceforge.net/projects/bitcoin/files/stats/json"
            "?start_date=2008-11-09&end_date=2010-06-30",
        )
        self.assertIsNone(code)
        self.assertIn("2008-12-01 .. 2008-12-15", log)
        self.assertRegex(log, r"2008-12\s+2")
        self.assertNotIn("December 2008:", log)

    def test_wayback_reads_origin_headers_using_head_on_the_raw_capture(self):
        origin = "https://example.test/fixture.pdf"
        timestamp = "20200101000000"
        origin_date = "Sat, 01 Jan 2000 00:00:00 GMT"
        replay_date = "Wed, 01 Jan 2020 00:00:00 GMT"
        response = contextlib.nullcontext(SimpleNamespace(headers={
            "X-Archive-Orig-Last-Modified": origin_date,
            "X-Archive-Orig-Content-Length": "123",
            "Last-Modified": replay_date,
            "Content-Length": "999",
        }))
        code, log = self.run_script(
            "wayback_orig_headers.py", response,
            f"https://web.archive.org/web/{timestamp}id_/{origin}",
            timestamp, origin, method="HEAD", request_target="urllib.request.OpenerDirector.open",
        )
        self.assertIsNone(code)
        self.assertIn(origin_date, log)
        self.assertNotIn(replay_date, log)
        self.assertRegex(log, r"GMT\s+123\s+https://example\.test/fixture\.pdf")
