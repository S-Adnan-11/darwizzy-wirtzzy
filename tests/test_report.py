"""Fictional saved-run rendering and local-asset boundary checks."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from darwizzy_wirtzzy import baseline, report, runs
from darwizzy_wirtzzy.baseline import InputError

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "fictional_player_seasons.csv"


def png(width=1, height=1, pixels=b"\x00\xff\x00\x00"):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.rows = baseline.load_csv(EXAMPLE)
        self.run = runs.build_run(self.rows, "2025/26")
        self.saved = self.root / "run"
        runs.save_run(self.run, self.saved)
        self.output = self.root / "desk"

    def context(self, **fields):
        path = self.root / "context.json"
        path.write_text(json.dumps({"schema_version": 1, **fields}), encoding="utf-8")
        return path

    def photo(self, **overrides):
        data = png()
        (self.root / "portrait.png").write_bytes(data)
        return {"player_id": "fictional-001", "path": "portrait.png", "sha256": sha256(data).hexdigest(),
                "source": "Fictional studio", "permission": "Original fictional test illustration", "kind": "fictional",
                "identity_verified": True, **overrides}

    def candidates(self):
        return [{**{key: row[key] for key in ("player_id", "player_name", "season", "club", "position")},
                 "status": "eligible", "reason": "Qualified fictional input"} for row in self.run["result"]["players"]]

    def test_report_reads_verified_results_without_fitting_or_networking(self):
        with patch("darwizzy_wirtzzy.baseline.fit", side_effect=AssertionError("no fitting")), \
             patch("urllib.request.urlopen", side_effect=AssertionError("no networking")):
            summary = report.generate_report(self.saved, self.output)
        self.assertEqual(summary["currency"], "EUR")
        self.assertEqual(summary["displayed_identity_count"], 5)
        self.assertEqual(summary["photo_count"], 0)
        self.assertEqual(summary["result_sha256"], self.run["manifest"]["result_sha256"])
        self.assertEqual({entry.name for entry in self.output.iterdir()}, {"index.html", "assets", "bundle.json"})
        self.assertEqual({entry.name for entry in (self.output / "assets").iterdir()},
                         {"workspace.css", "workspace.js", "BarlowCondensed-Bold.ttf", "OFL.txt"})
        html = (self.output / "index.html").read_text(encoding="utf-8")
        self.assertIn("connect-src 'none'", html)
        payload = re.search(r'data-sha256="([a-f0-9]{64})">(.*?)</script>', html, re.DOTALL)
        self.assertEqual(sha256(payload[2].encode()).hexdigest(), payload[1])
        data = json.loads(payload[2])
        self.assertEqual(data["result"], self.run["result"])
        self.assertNotIn(str(self.root), html)
        self.assertNotIn("__REPORT_JSON__", html)
        javascript = (self.output / "assets" / "workspace.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", javascript)
        self.assertNotIn("eval(", javascript)
        self.assertIn('image.addEventListener("error", fallback', javascript)

    def test_hostile_names_are_json_text_and_cannot_close_the_data_script(self):
        hostile = '</script><img src=x onerror="alert(1)"> & <script>'
        rows = [replace(row, player_name=hostile) if row.player_id == "fictional-001" else row for row in self.rows]
        run = runs.build_run(rows, "2025/26")
        saved = self.root / "hostile"
        runs.save_run(run, saved)
        report.generate_report(saved, self.output)
        html = (self.output / "index.html").read_text(encoding="utf-8")
        self.assertNotIn(hostile, html)
        self.assertIn(r'\u003c/script\u003e', html)
        self.assertEqual(html.count('<script id="report-data"'), 1)

    def test_browser_view_preserves_counts_beyond_javascript_integer_range(self):
        huge = int("9" * 310)
        rows = [replace(row, minutes=huge, goals=huge - 1, assists=huge - 2)
                if row.player_id == "fictional-001" else row for row in self.rows]
        run = runs.build_run(rows, "2025/26")
        saved = self.root / "large-counts"
        runs.save_run(run, saved)
        original = (saved / "result.json").read_bytes()
        report.generate_report(saved, self.output)
        html = (self.output / "index.html").read_text(encoding="utf-8")
        payload = re.search(r'data-sha256="[a-f0-9]{64}">(.*?)</script>', html, re.DOTALL)[1]
        data = json.loads(payload)
        player = next(row for row in data["result"]["players"] if row["player_id"] == "fictional-001")
        self.assertEqual(player["minutes"], str(huge))
        self.assertEqual(player["goals"], str(huge - 1))
        self.assertEqual(player["assists"], str(huge - 2))
        self.assertEqual(player["predictions"], run["result"]["players"][0]["predictions"])
        self.assertEqual(data["manifest"]["result_sha256"], run["manifest"]["result_sha256"])
        self.assertEqual((saved / "result.json").read_bytes(), original)
        self.assertNotIn("Infinity", payload)
        self.assertIs(report._browser_value(True), True)
        self.assertEqual(report._browser_value(9_007_199_254_740_991), 9_007_199_254_740_991)
        self.assertEqual(report._browser_value(9_007_199_254_740_992), "9007199254740992")

    def test_altered_result_fails_before_creating_output(self):
        path = self.saved / "result.json"
        result = json.loads(path.read_text(encoding="utf-8"))
        result["players"][0]["player_name"] = "Changed Fictional Player"
        path.write_text(json.dumps(result), encoding="utf-8")
        with self.assertRaises(InputError):
            report.generate_report(self.saved, self.output)
        self.assertFalse(self.output.exists())

    def test_overwrite_refusal_preserves_existing_content(self):
        self.output.mkdir()
        marker = self.output / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(InputError, "already exists"):
            report.generate_report(self.saved, self.output)
        self.assertEqual(marker.read_text(), "keep")

    def test_publication_lock_and_failed_writes_leave_no_partial_bundle(self):
        lock = self.root / (".valuation-report-lock-" + sha256(self.output.name.encode()).hexdigest())
        lock.mkdir()
        with self.assertRaisesRegex(InputError, "locked"):
            report.generate_report(self.saved, self.output)
        self.assertTrue(lock.is_dir())
        self.assertFalse(self.output.exists())
        lock.rmdir()
        with patch.object(Path, "write_bytes", side_effect=OSError("fictional disk full")):
            with self.assertRaises(OSError):
                report.generate_report(self.saved, self.output)
        self.assertFalse(self.output.exists())
        self.assertFalse(any(path.name.startswith(".valuation-report-") for path in self.root.iterdir()))

    def test_local_photo_bytes_are_verified_and_copied_under_digest_name(self):
        photo = self.photo()
        summary = report.generate_report(self.saved, self.output, self.context(photos=[photo]))
        self.assertEqual(summary["photo_count"], 1)
        copied = self.output / "assets" / ("photo-" + photo["sha256"] + ".png")
        self.assertEqual(copied.read_bytes(), png())
        html = (self.output / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("portrait.png", html)
        self.assertIn('"kind":"fictional"', html)
        self.assertIn('"width":1', html)

    def test_photo_identity_permission_digest_path_and_content_fail_closed(self):
        cases = [
            {"player_id": "wrong-id"}, {"identity_verified": False}, {"kind": "unknown"}, {"permission": ""},
            {"sha256": "0" * 64}, {"path": "../portrait.png"}, {"path": "C:/portrait.png"},
            {"path": "https://example.invalid/portrait.png"}, {"path": "folder\\portrait.png"},
        ]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                photo = self.photo(**overrides)
                with self.assertRaises((InputError, OSError)):
                    report.generate_report(self.saved, self.output, self.context(photos=[photo]))
                self.assertFalse(self.output.exists())
        photo = self.photo()
        with self.assertRaisesRegex(InputError, "unique"):
            report.generate_report(self.saved, self.output, self.context(photos=[photo, photo]))
        for data, extension in [(b"<svg onload='alert(1)'></svg>", ".svg"), (b"<html>not an image</html>", ".png"),
                                (png(2049), ".png"), (png(pixels=b"x" * 1000), ".png"),
                                (png() + b"<script>bad</script>", ".png"), (png()[:-1], ".png")]:
            with self.subTest(extension=extension, size=len(data)):
                path = self.root / ("bad" + extension); path.write_bytes(data)
                photo = self.photo(path=path.name, sha256=sha256(data).hexdigest())
                with self.assertRaises(InputError):
                    report.generate_report(self.saved, self.output, self.context(photos=[photo]))

    def test_context_and_asset_reads_enforce_the_actual_stream_byte_limit(self):
        path = self.root / "bounded.bin"
        path.write_bytes(b"12345")
        self.assertEqual(report._read_bounded(path, 5, "Fixture"), b"12345")
        with self.assertRaisesRegex(InputError, "exceeds"):
            report._read_bounded(path, 4, "Fixture")
        photo = self.photo()
        (self.root / "oversized.png").write_bytes(b"x" * (report.MAX_IMAGE_BYTES + 1))
        photo.update(path="oversized.png")
        with self.assertRaisesRegex(InputError, "4 MiB"):
            report.generate_report(self.saved, self.output, self.context(photos=[photo]))
        self.assertFalse(self.output.exists())

    def test_photo_provenance_never_embeds_url_credentials_or_secret_fields(self):
        unsafe = ["http://example.invalid/photo", "https://person:password@example.invalid/photo",
                  "https://example.invalid/photo?token=private", "https://example.invalid/photo?api_key=private",
                  "https://example.invalid/photo?KEY=private", "https://example.invalid/photo?signature=private",
                  "https://example.invalid/photo#access_token=private", "License https://example.invalid/?authorization=private"]
        for field in ("source", "permission"):
            for source in unsafe:
                with self.subTest(field=field, source=source):
                    photo = self.photo(**{field: source})
                    with self.assertRaises(InputError):
                        report.generate_report(self.saved, self.output, self.context(photos=[photo]))
                    self.assertFalse(self.output.exists())
        photo = self.photo(source="https://example.invalid/portraits/fictional-001",
                           permission="Fictional studio; license https://example.invalid/license#attribution")
        report.generate_report(self.saved, self.output, self.context(photos=[photo]))

    def test_coverage_inventory_includes_pending_unavailable_excluded_and_zero_ready_club(self):
        candidates = self.candidates()
        for index, state in enumerate(("pending_acquisition", "source_unavailable", "excluded")):
            candidates.append({"player_id": "unscored-" + str(index), "season": "2025/26", "player_name": "Fictional Candidate " + str(index),
                               "club": "Zero Ready FC", "position": "Forward", "status": state, "reason": "Fictional " + state})
        summary = report.generate_report(self.saved, self.output, self.context(coverage={"snapshot_date": "2026-07-01", "candidates": candidates}))
        self.assertEqual(summary["displayed_identity_count"], 8)
        html = (self.output / "index.html").read_text(encoding="utf-8")
        self.assertIn('"pending_acquisition":1', html)
        self.assertIn("Zero Ready FC", html)
        self.assertIn('"source_unavailable":1', html)
        self.assertIn('"excluded":1', html)

    def test_context_schema_dates_keys_and_candidate_identity_are_strict(self):
        invalid = [
            {"schema_version": True}, {"schema_version": 2}, {"unknown": []},
            {"snapshot_date": "2026-02-31"}, {"snapshot_date": "2026-6-01"},
            {"coverage": {"snapshot_date": "2026-02-31", "candidates": self.candidates()}},
            {"coverage": {"snapshot_date": "2026-07-01", "candidates": self.candidates()[:-1]}},
            {"coverage": {"snapshot_date": "2026-07-01", "candidates": self.candidates() + [self.candidates()[0]]}},
            {"coverage": {"snapshot_date": "2026-07-01", "candidates": [{**row, "club": "Wrong Club"} for row in self.candidates()]}},
            {"fees": [{"player_id": "wrong-id", "season": "2025/26", "transfers": []}]},
        ]
        for fields in invalid:
            with self.subTest(fields=fields):
                with self.assertRaises(InputError):
                    report.generate_report(self.saved, self.output, self.context(**fields))
                self.assertFalse(self.output.exists())
        path = self.root / "context.json"
        path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
        with self.assertRaisesRegex(InputError, "Duplicate"):
            report.generate_report(self.saved, self.output, path)

    def test_fee_qualification_is_supplementary_and_cannot_change_predictions(self):
        move = {"player_id": "fictional-001", "date": "2026-06-20", "type": "permanent", "origin": "Cloudbridge FC",
                "destination": "Paper Athletic", "currency": "EUR", "amount_eur": "19000000", "fee_status": "known",
                "basis": "guaranteed", "source": "Fictional transfer register", "identity_verified": True, "record_verified": True}
        context = self.context(snapshot_date="2026-07-01", fees=[{"player_id": "fictional-001", "season": "2025/26", "transfers": [move]}])
        report.generate_report(self.saved, self.output, context)
        html = (self.output / "index.html").read_text(encoding="utf-8")
        payload = re.search(r'data-sha256="[a-f0-9]{64}">(.*?)</script>', html, re.DOTALL)[1]
        data = json.loads(payload)
        self.assertEqual(data["result"], self.run["result"])
        fee = next(iter(data["context"]["fees"].values()))
        self.assertEqual(fee["status"], "known")
        self.assertEqual(fee["amount_eur"], "19000000.00")
        self.assertEqual(fee["elapsed_days"], 27)


if __name__ == "__main__":
    unittest.main()
