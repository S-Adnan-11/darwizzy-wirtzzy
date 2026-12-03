"""Saved-run, discovery and hostile-input checks use invented players only."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import csv
import copy
from dataclasses import replace
from datetime import date
from decimal import Decimal, localcontext
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from darwizzy_wirtzzy import baseline, discovery, regression, runs
from darwizzy_wirtzzy.cli import main

HAS_MODEL = importlib.util.find_spec("sklearn") is not None
MODEL_SKIP = "Install the optional model dependencies to test Ridge"


def row(player_id, *, season="2021/22", role="Forward", value="10.01", minutes=900, name="Invented Alex", club="Paper Town", age=24):
    end = int(season[:4]) + 1
    return baseline.PlayerSeason(player_id, name, season, club, role, age, minutes, 0, 0,
                                 date(end, 5, 20), date(end, 6, 1), Decimal(value))


def fixture():
    return [row("t1", value="10.01"), row("t2", value="10.02"),
            row("t3", role="Defender", value="4.00"),
            row("e1", season="2023/24", value="10.01"),
            row("e2", season="2023/24", value="10.03", club="Ink United", age=31, minutes=1900),
            row("e3", season="2023/24", role="Defender", value="3.99", age=20),
            row("e-zero", season="2023/24", minutes=0),
            row("e-unsupported", season="2023/24", role="Goalkeeper")]


class Case:
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.csv = self.root / "fictional.csv"
        self.rows = fixture()
        self.write()

    def write(self, records=None):
        with self.csv.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=baseline.FIELDS)
            writer.writeheader()
            writer.writerows(records if records is not None else [discovery.player_record(item) for item in self.rows])

    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(args))
        return code, out.getvalue(), err.getvalue()

    def reseal(self, run):
        run["manifest"]["result_sha256"] = runs.digest(run["result"])
        run["manifest"]["canonical_input_sha256"] = runs.digest(run["input"])
        run["manifest"]["manifest_sha256"] = runs.digest({key: value for key, value in run["manifest"].items() if key != "manifest_sha256"})


class DiscoveryTests(Case, unittest.TestCase):
    def test_validate_and_discover_never_fit(self):
        with patch.object(baseline, "fit", side_effect=AssertionError("fit")), patch.object(regression, "fit_training", side_effect=AssertionError("fit")):
            code, out, err = self.invoke("validate", "--input", str(self.csv))
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out)["row_count"], 8)
            code, out, err = self.invoke("players", "--input", str(self.csv), "--season", "2023/24", "--name", "aLeX", "--club", "paper town")
            result = json.loads(out)
            self.assertEqual(code, 0)
            self.assertEqual([item["player_id"] for item in result["players"]], ["e-unsupported", "e-zero", "e1", "e3"])

    def test_duplicate_names_keep_distinct_stable_ids_and_no_match_is_empty(self):
        result = discovery.players(self.rows, name="alex", season="2023/24")
        self.assertEqual(result["match_count"], 5)
        self.assertEqual(len({item["player_id"] for item in result["players"]}), 5)
        self.assertEqual(discovery.players(self.rows, name="missing")["players"], [])
        self.assertEqual(discovery.players(list(reversed(self.rows))), discovery.players(self.rows))

    def test_invalid_filter_season_and_input_are_actionable(self):
        code, out, err = self.invoke("players", "--input", str(self.csv), "--season", "2023/25")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("Invalid season", err)
        records = [discovery.player_record(self.rows[0])]
        for field, value in (("player_name", "Name\x00bad"), ("club", "\u202eevil"), ("player_id", "x" * 513),
                             ("reference_eur", "9" * 129), ("reference_eur", "1e-999999")):
            with self.subTest(field=field, value=value[:20]):
                self.write([{**records[0], field: value}])
                code, out, err = self.invoke("validate", "--input", str(self.csv))
                self.assertEqual((code, out), (2, ""))
                self.assertIn("CSV line 2", err)

    def test_safe_unicode_quotes_and_newlines_preserve_contract(self):
        records = [discovery.player_record(self.rows[0])]
        records[0]["player_name"] = 'Invented Éva "\\\n</script>'
        self.write(records)
        code, out, err = self.invoke("players", "--input", str(self.csv))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["players"][0]["player_name"], records[0]["player_name"])


class RunTests(Case, unittest.TestCase):
    def test_shared_results_match_legacy_and_full_precision_metrics(self):
        run = runs.build_run(self.rows, "2023/24")
        self.assertEqual(run["result"]["evaluation"], baseline.evaluate(self.rows, "2023/24"))
        predictions = {item["player_id"]: item["predictions"]["median"] for item in run["result"]["players"]}
        self.assertEqual(predictions["e1"]["estimate_unrounded_eur"], "10.015")
        self.assertEqual(predictions["e1"]["estimate_eur"], "10.02")
        # Unrounded errors are .005, -.015 and .01: mean absolute .01, signed 0.
        self.assertEqual(run["result"]["models"]["median"]["metrics"], {
            "mean_absolute_error_eur": "0.01", "median_absolute_error_eur": "0.01", "mean_signed_error_eur": "0.00"})
        self.assertEqual(predictions["e-zero"]["status"], "zero_minutes")
        self.assertEqual(predictions["e-unsupported"]["status"], "no_training_for_position")
        self.assertEqual(run["result"]["coverage"], {"basis": "input_csv", "training_row_count": 3,
                         "holdout_row_count": 5, "paired_row_count": 3, "zero_minutes_count": 1,
                         "unsupported_position_count": 1})
        self.assertEqual(runs.verify_run(run), run)

    def test_subgroups_reconcile_counts_and_preserve_zero_denominators(self):
        result = runs.build_run(self.rows, "2023/24")["result"]
        details = result["models"]["median"]
        for groups in details["subgroups"].values():
            self.assertEqual(sum(item["candidate_row_count"] for item in groups), 5)
            self.assertEqual(sum(item["scored_row_count"] for item in groups), 3)
            self.assertEqual(sum(item["paired_row_count"] for item in groups), 3)
        unsupported = next(item for item in details["subgroups"]["position"] if item["group"] == "Goalkeeper")
        self.assertEqual(unsupported["scored_row_count"], 0)
        self.assertTrue(all(value is None for value in unsupported["metrics"].values()))
        self.assertEqual(details["largest_misses"][0]["player_id"], "e2")

    def test_overlap_sensitivity_reuses_predictions(self):
        self.rows[3] = replace(self.rows[3], player_id="t1")
        with patch.object(baseline, "fit", wraps=baseline.fit) as fit:
            details = runs.build_run(self.rows, "2023/24")["result"]["models"]["median"]
        self.assertEqual(fit.call_count, 1)
        self.assertEqual(details["training_id_overlap_count"], 1)
        self.assertEqual(details["unseen_to_fit"]["scored_row_count"], 2)

    def test_save_load_is_immutable_and_verify_does_not_fit(self):
        run = runs.build_run(self.rows, "2023/24")
        destination = self.root / "run"
        runs.save_run(run, destination)
        with patch.object(baseline, "fit", side_effect=AssertionError("fit")), patch.object(regression, "fit_training", side_effect=AssertionError("fit")):
            self.assertEqual(runs.load_run(destination), run)
            code, out, err = self.invoke("verify-run", "--run", str(destination))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["status"], "verified")
        before = {item.name: item.read_bytes() for item in destination.iterdir()}
        with self.assertRaisesRegex(baseline.InputError, "already exists"):
            runs.save_run(run, destination)
        self.assertEqual(before, {item.name: item.read_bytes() for item in destination.iterdir()})

    def test_save_cli_preserves_stdout_and_hashes_same_input_bytes(self):
        args = ["evaluate", "--input", str(self.csv), "--season", "2023/24", "--format", "json"]
        old = self.invoke(*args)
        new = self.invoke(*args, "--save-run", str(self.root / "run"))
        self.assertEqual(old, new)
        import hashlib
        self.assertEqual(runs.load_run(self.root / "run")["manifest"]["input_sha256"], hashlib.sha256(self.csv.read_bytes()).hexdigest())
        code, out, err = self.invoke(*args, "--save-run", str(self.root / "run"))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("already exists", err)

    def test_saved_stable_key_lookup_and_missing_model_need_no_fit(self):
        destination = self.root / "run"
        runs.save_run(runs.build_run(self.rows, "2023/24"), destination)
        with patch.object(baseline, "fit", side_effect=AssertionError("fit")), patch.object(regression, "fit_training", side_effect=AssertionError("fit")):
            code, out, err = self.invoke("lookup-run", "--run", str(destination), "--season", "2023/24", "--player-id", "e1")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out)["estimate_eur"], "10.02")
            code, out, err = self.invoke("lookup-run", "--run", str(destination), "--season", "2023/24", "--player-id", "missing")
            self.assertEqual((code, out), (2, ""))
            self.assertIn("not found", err)
            with self.assertRaisesRegex(baseline.InputError, "does not include ridge"):
                runs.lookup_run(destination, "e1", "2023/24", "ridge")

    def test_tampered_result_and_manifest_fail_before_output(self):
        destination = self.root / "run"
        runs.save_run(runs.build_run(self.rows, "2023/24"), destination)
        result_path = destination / "result.json"
        data = json.loads(result_path.read_text())
        data["players"][0]["player_name"] = "Changed"
        result_path.write_text(json.dumps(data))
        code, out, err = self.invoke("verify-run", "--run", str(destination))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("digest mismatch", err)
        run = runs.build_run(self.rows, "2023/24")
        run["manifest"]["settings"]["ridge_alpha"] = 2
        with self.assertRaisesRegex(baseline.InputError, "manifest digest"):
            runs.verify_run(run)

    def test_resealed_invalid_schema_and_inconsistent_metrics_fail(self):
        for mutate in (lambda run: run["result"]["models"]["median"]["metrics"].update(mean_absolute_error_eur="123.00"),
                       lambda run: run["result"]["players"][0]["predictions"]["median"].update(status="ok"),
                       lambda run: run["manifest"].update(split={}),
                       lambda run: run["manifest"].update(settings={}),
                       lambda run: run["manifest"]["settings"].update(ridge_alpha=True),
                       lambda run: run["result"].update(schema_version=True),
                       lambda run: run["result"]["coverage"].update(zero_minutes_count=True),
                       lambda run: run["input"][0].update(age_at_cutoff=True)):
            with self.subTest(mutation=mutate):
                run = runs.build_run(self.rows, "2023/24")
                mutate(run)
                self.reseal(run)
                with self.assertRaises(baseline.InputError):
                    runs.verify_run(run)

    def test_resealed_manifest_requires_computation_modules_and_nonempty_identity(self):
        original = runs.build_run(self.rows, "2023/24")
        for missing in (None, *sorted(runs.COMPUTATION_MODULES)):
            with self.subTest(missing_module=missing):
                run = copy.deepcopy(original)
                implementation = run["manifest"]["implementation"]
                if missing is None:
                    implementation["module_sha256"] = {}
                else:
                    implementation["module_sha256"].pop(missing)
                implementation["source_sha256"] = runs.digest(implementation["module_sha256"])
                self.reseal(run)
                with self.assertRaisesRegex(baseline.InputError, "required computation modules"):
                    runs.verify_run(run)
        for area, fields in (("implementation", ("package_version",)),
                             ("environment", ("python", "implementation", "platform"))):
            for field in fields:
                for value in ("", " ", "x" * 129, "CPython\x1b", "3.15\n", "\u202eLinux"):
                    with self.subTest(area=area, field=field, value=value[:20]):
                        run = copy.deepcopy(original)
                        run["manifest"][area][field] = value
                        self.reseal(run)
                        with self.assertRaisesRegex(baseline.InputError, "identity"):
                            runs.verify_run(run)

    def test_implementation_identity_allows_additional_presentation_modules(self):
        run = runs.build_run(self.rows, "2023/24")
        implementation = run["manifest"]["implementation"]
        implementation["module_sha256"].update({"report.py": "a" * 64, "context.py": "b" * 64})
        implementation["source_sha256"] = runs.digest(implementation["module_sha256"])
        self.reseal(run)
        self.assertEqual(runs.verify_run(run), run)

    def test_duplicate_json_keys_nonfinite_and_extra_files_fail(self):
        destination = self.root / "run"
        runs.save_run(runs.build_run(self.rows, "2023/24"), destination)
        path = destination / "manifest.json"
        original = path.read_text()
        for text in ('{"schema_version":1,"schema_version":1}', '{"schema_version":NaN}', '[' * 10000):
            with self.subTest(text=text[:40]):
                path.write_text(text)
                with self.assertRaises(baseline.InputError):
                    runs.load_run(destination)
        path.write_text(original)
        (destination / "unexpected.txt").write_text("no")
        with self.assertRaisesRegex(baseline.InputError, "exactly"):
            runs.load_run(destination)

    def test_interrupted_write_leaves_no_destination_and_unwritable_fails(self):
        run = runs.build_run(self.rows, "2023/24")
        with patch("darwizzy_wirtzzy.runs.os.fsync", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                runs.save_run(run, self.root / "failed")
        self.assertFalse((self.root / "failed").exists())
        self.assertFalse(list(self.root.glob(".valuation-run-*")))
        with patch("darwizzy_wirtzzy.runs.os.rename", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                runs.save_run(run, self.root / "denied")
        self.assertFalse((self.root / "denied").exists())
        self.assertFalse(list(self.root.glob(".valuation-lock-*")))
        with self.assertRaisesRegex(baseline.InputError, "parent"):
            runs.save_run(run, self.root / "missing-parent" / "run")

    def test_concurrent_writers_publish_exactly_one_complete_run(self):
        run = runs.build_run(self.rows, "2023/24")
        destination = self.root / "concurrent"
        def save():
            try:
                runs.save_run(run, destination)
                return "saved"
            except baseline.InputError:
                return "refused"
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda index: save(), range(2)))
        self.assertEqual(sorted(outcomes), ["refused", "saved"])
        self.assertEqual(runs.load_run(destination), run)
        self.assertFalse(list(self.root.glob(".valuation-run-*")))
        self.assertFalse(list(self.root.glob(".valuation-lock-*")))

    def test_save_refuses_any_file_above_the_read_limit(self):
        run = runs.build_run(self.rows, "2023/24")
        with patch.object(runs, "MAX_BYTES", 100):
            with self.assertRaisesRegex(baseline.InputError, "64 MiB"):
                runs.save_run(run, self.root / "too-large")
        self.assertFalse((self.root / "too-large").exists())
        self.assertFalse(list(self.root.glob(".valuation-run-*")))

    def test_resealed_median_prediction_must_match_saved_role_median(self):
        run = runs.build_run(self.rows, "2023/24")
        run["result"]["position_medians_eur"]["Forward"] = "99.00"
        self.reseal(run)
        with self.assertRaisesRegex(baseline.InputError, "match position medians"):
            runs.verify_run(run)

    def test_zero_denominator_metrics_are_null_not_zero(self):
        rows = [item if item.season == "2021/22" else replace(item, minutes=0) for item in self.rows]
        run = runs.build_run(rows, "2023/24")
        self.assertEqual(run["result"]["coverage"]["paired_row_count"], 0)
        self.assertTrue(all(value is None for value in run["result"]["models"]["median"]["metrics"].values()))
        runs.verify_run(run)


@unittest.skipUnless(HAS_MODEL, MODEL_SKIP)
class ModelRunTests(Case, unittest.TestCase):
    def test_paired_results_parity_and_fit_once(self):
        with patch.object(baseline, "fit", wraps=baseline.fit) as median_fit, patch.object(regression, "fit_training", wraps=regression.fit_training) as ridge_fit:
            run = runs.build_run(self.rows, "2023/24", ("median", "ridge"))
        self.assertEqual((median_fit.call_count, ridge_fit.call_count), (1, 1))
        self.assertEqual(run["result"]["evaluation"], regression.compare(self.rows, "2023/24"))
        self.assertEqual(run["result"]["models"]["ridge"]["metrics"], {name: regression.evaluate(self.rows, "2023/24")[name] for name in runs.METRICS})
        runs.save_run(run, self.root / "run")
        with patch.object(regression, "fit_training", side_effect=AssertionError("fit")):
            runs.load_run(self.root / "run")

    def test_ridge_only_preserves_unrounded_estimates_and_settings(self):
        run = runs.build_run(self.rows, "2023/24", ("ridge",))
        self.assertEqual(list(run["result"]["models"]), ["ridge"])
        self.assertEqual(run["manifest"]["settings"]["ridge_alpha"], 1.0)
        self.assertEqual(set(run["manifest"]["environment"]["packages"]), {"scikit-learn", "numpy", "scipy"})
        self.assertEqual(run["result"]["evaluation"], regression.evaluate(self.rows, "2023/24"))
        runs.verify_run(run)


if __name__ == "__main__":
    unittest.main()
