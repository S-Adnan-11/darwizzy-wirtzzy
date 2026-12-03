"""Functional CI checks using only the repository's fictional examples."""

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MODEL_CLASSES = {"test_regression.RegressionTests", "test_cli_json.ModelJsonContractTests", "test_runs.ModelRunTests"}
MODEL_SKIP = "Install the optional model dependencies to test Ridge"
METRICS = ("mean_absolute_error_eur", "median_absolute_error_eur", "mean_signed_error_eur")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def check_dependencies(mode):
    require(sys.prefix != sys.base_prefix, "Run CI checks in a clean virtual environment")
    present = importlib.util.find_spec("sklearn") is not None
    require(present == (mode == "model"), f"{mode} environment has the wrong optional dependencies")
    if present:
        import sklearn
        print(f"Model dependency: scikit-learn {sklearn.__version__}", flush=True)
    else:
        require(all(importlib.util.find_spec(name) is None for name in ("numpy", "scipy")),
                "Base environment contains optional numeric dependencies")


def flatten(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from flatten(test)
        else:
            yield test


class Result(unittest.TextTestResult):
    def startTestRun(self):
        super().startTestRun()
        self.succeeded = set()

    def addSuccess(self, test):
        super().addSuccess(test)
        self.succeeded.add(test.id())


def source(mode):
    check_dependencies(mode)
    sys.path.insert(0, str(ROOT))
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
    tests = list(flatten(suite))
    model_ids = {test.id() for test in tests if test.id().rsplit(".", 1)[0] in MODEL_CLASSES}
    require(any(name.startswith("test_regression.RegressionTests.") for name in model_ids),
            "Optional-model tests were not discovered")
    result = unittest.TextTestRunner(verbosity=2, resultclass=Result).run(suite)
    skipped = {test.id() for test, reason in result.skipped}
    expected = model_ids if mode == "base" else set()
    require(skipped == expected, f"Unexpected skipped tests: {sorted(skipped ^ expected)}")
    require(all(reason == MODEL_SKIP for test, reason in result.skipped), "Unexpected skip reason")
    require(result.wasSuccessful() and not result.expectedFailures, "Source tests failed")
    if mode == "model":
        require(model_ids <= result.succeeded, "Optional-model tests did not all execute successfully")
    print(f"Source: {result.testsRun - len(skipped)} passed; {len(skipped)} expected optional-model skips; "
          f"{len(model_ids - skipped)} model tests executed", flush=True)


def wheel_contents():
    wheels = list((ROOT / "dist").glob("*.whl"))
    require(len(wheels) == 1, "Expected exactly one built wheel")
    modules = {"__init__.py", "__main__.py", "baseline.py", "cli.py", "regression.py", "discovery.py", "runs.py", "context.py", "report.py"}
    # The versioned CLI contract adds this module without changing package dependencies.
    if (ROOT / "darwizzy_wirtzzy/output.py").is_file():
        modules.add("output.py")
    modules |= {"static/workspace.html", "static/workspace.css", "static/workspace.js",
                "static/BarlowCondensed-Bold.ttf", "static/OFL.txt"}
    package = {"darwizzy_wirtzzy/" + name for name in modules}
    metadata = {"METADATA", "WHEEL", "RECORD", "entry_points.txt", "top_level.txt"}
    metadata_dir = wheels[0].name.rsplit("-", 3)[0] + ".dist-info"
    with zipfile.ZipFile(wheels[0]) as archive:
        names = archive.namelist()
        require(len(names) == len(set(names)), "Duplicate wheel members")
        require(package <= set(names), "Wheel is missing package modules")
        for name in names:
            path = PurePosixPath(name)
            require(not path.is_absolute() and ".." not in path.parts, "Unsafe wheel path")
            allowed_metadata = (len(path.parts) == 2 and
                                path.parts[0] == metadata_dir and
                                path.name in metadata)
            require(name in package or allowed_metadata, f"Unexpected wheel member: {name}")
        for name in package:
            require(archive.read(name) == (ROOT / name).read_bytes(), f"Stale wheel module: {name}")
    print(f"Wheel contents: {len(names)} allowlisted members; package bytes match source", flush=True)
    return modules


def sdist_contents():
    archives = list((ROOT / "dist").glob("*.tar.gz"))
    require(len(archives) == 1, "Expected exactly one source distribution")
    package = {"darwizzy_wirtzzy/" + name for name in (
        "__init__.py", "__main__.py", "baseline.py", "cli.py", "regression.py", "output.py",
        "discovery.py", "runs.py", "context.py", "report.py", "static/workspace.html",
        "static/workspace.css", "static/workspace.js", "static/BarlowCondensed-Bold.ttf", "static/OFL.txt")}
    metadata = {"PKG-INFO", "SOURCES.txt", "dependency_links.txt", "entry_points.txt", "requires.txt", "top_level.txt"}
    root_files = {"README.md", "pyproject.toml", "setup.cfg", "PKG-INFO", "MANIFEST.in",
                  "requirements-model-win-py315.txt", "examples/fictional_player_seasons.csv",
                  "examples/fictional_regression_seasons.csv", "examples/fictional_context.json",
                  "docs/workspace.md", "ci/check.py"}
    tests = {"tests/" + path.name for path in (ROOT / "tests").glob("test_*.py")}
    with tarfile.open(archives[0], "r:gz") as archive:
        members = archive.getmembers()
        require(len(members) == len({member.name for member in members}), "Duplicate sdist members")
        roots = {PurePosixPath(member.name).parts[0] for member in members}
        require(len(roots) == 1, "Source distribution has multiple roots")
        for member in members:
            path = PurePosixPath(member.name)
            require(not path.is_absolute() and ".." not in path.parts and not member.issym() and not member.islnk(),
                    "Unsafe sdist member")
            if member.isdir():
                continue
            name = PurePosixPath(*path.parts[1:]).as_posix()
            parts = PurePosixPath(name).parts
            allowed = (name in package | root_files | tests or
                       (len(parts) == 2 and parts[0] == "darwizzy_wirtzzy.egg-info" and parts[1] in metadata))
            require(member.isfile() and allowed, f"Unexpected source distribution member: {name}")
            if name in package | tests | (root_files - {"setup.cfg", "PKG-INFO"}):
                require(archive.extractfile(member).read() == (ROOT / name).read_bytes(), f"Stale sdist file: {name}")
        archive_names = {PurePosixPath(*PurePosixPath(member.name).parts[1:]).as_posix() for member in members}
        require(package | (root_files - {"setup.cfg", "PKG-INFO"}) <= archive_names,
                "Source distribution is missing package, examples or reproducibility files")
    print(f"Source distribution: {len(members)} allowlisted members; package bytes match source", flush=True)


def wheel(mode):
    check_dependencies(mode)
    modules = wheel_contents()
    env = {key: value for key, value in os.environ.items() if key not in ("PYTHONPATH", "PYTHONHOME")}
    console = Path(sysconfig.get_path("scripts")) / ("darwizzy-wirtzzy.exe" if os.name == "nt" else "darwizzy-wirtzzy")
    require(console.is_file(), "Installed console entry point is missing")
    commands = 0
    with tempfile.TemporaryDirectory(prefix="fictional-cli-") as temporary:
        cwd = Path(temporary).resolve()
        require(not cwd.is_relative_to(ROOT), "Installed checks must run outside the checkout")

        def run(prefix, args, expected=0, error=None):
            nonlocal commands
            value = subprocess.run([*map(str, prefix), *map(str, args)], cwd=cwd, env=env,
                                   capture_output=True, text=True, encoding="utf-8", timeout=60)
            commands += 1
            require(value.returncode == expected, f"CLI exit {value.returncode}, expected {expected}: {value.stderr}")
            if expected:
                require(not value.stdout and error in value.stderr, "Expected empty stdout and actionable stderr")
            else:
                require(not value.stderr, f"Unexpected stderr: {value.stderr}")
            return value.stdout

        module = [sys.executable, "-I", "-B", "-m", "darwizzy_wirtzzy"]
        probe = "import json,sys; from pathlib import Path; import darwizzy_wirtzzy; print(json.dumps({'file': str(Path(darwizzy_wirtzzy.__file__).resolve()), 'prefix': sys.prefix}))"
        origin = json.loads(run([sys.executable, "-I", "-B", "-c", probe], []))
        installed = Path(origin["file"]).parent
        require(installed.is_relative_to(Path(sys.prefix).resolve()) and not installed.is_relative_to(ROOT),
                "Package imports came from source instead of the installed wheel")
        for name in modules:
            require(hashlib.sha256((installed / name).read_bytes()).digest() ==
                    hashlib.sha256((ROOT / "darwizzy_wirtzzy" / name).read_bytes()).digest(),
                    f"Installed module differs from wheel: {name}")

        def args(action, fixture, *options):
            return [action, "--input", ROOT / "examples" / fixture, "--season", "2025/26", *options]

        small = "fictional_player_seasons.csv"
        large = "fictional_regression_seasons.csv"
        cases = {
            "median-evaluate": args("evaluate", small),
            "median-lookup": args("lookup", small, "--player-id", "fictional-001"),
        }
        model_cases = {
            "ridge-evaluate": args("evaluate", large, "--model", "ridge"),
            "comparison": args("evaluate", large, "--compare"),
            "ridge-lookup": args("lookup", large, "--player-id", "fictional-r08", "--model", "ridge"),
        }
        if mode == "model":
            cases.update(model_cases)
        versioned = "output.py" in modules
        objects = {}
        for label, arguments in cases.items():
            default = [run(prefix, arguments) for prefix in (module, [console])]
            require(default[0] == default[1], f"Module/console output differs: {label}")
            objects[label] = json.loads(default[0])
            require("schema_version" not in objects[label], "Default output changed from legacy JSON")
            if versioned:
                expected_model = "comparison" if label == "comparison" else label.split("-")[0]
                for prefix in (module, [console]):
                    require(run(prefix, [*arguments, "--format", "legacy"]) == default[0], "Explicit legacy output differs")
                    raw = run(prefix, [*arguments, "--format", "json"])
                    value = json.loads(raw, parse_constant=lambda value: require(False, "Nonfinite JSON"))
                    require(len(raw.splitlines()) == 1 and raw.endswith("\n"), "Versioned JSON must be one line")
                    require(type(value.get("schema_version")) is int and value["schema_version"] == 1 and
                            value["currency"] == "EUR" and value["command"] == arguments[0] and
                            value["model"] == expected_model, "Invalid versioned JSON identity")
                    if arguments[0] == "evaluate":
                        scored = objects[label].get("paired_row_count", objects[label].get("evaluated_row_count"))
                        require(value["scored_row_count"] == scored, "Invalid versioned scored count")
                        for details in value["models"].values():
                            require(all(isinstance(details.get(key), str) and
                                        re.fullmatch(r"-?\d+\.\d{2}", details[key]) for key in METRICS),
                                    "Versioned metrics must be EUR decimal strings")
                    else:
                        require(all(value[key] == item for key, item in objects[label].items()), "Versioned lookup changed values")
            print(f"Installed {label}: module/console default" + (" + legacy/versioned JSON" if versioned else ""), flush=True)

        evaluation = objects["median-evaluate"]
        require(all(evaluation[key] == value for key, value in {
            "training_row_count": 5, "holdout_row_count": 5, "evaluated_row_count": 3,
            "skipped_zero_minutes": 1, "skipped_unseen_position": 1,
            "mean_absolute_error_eur": "1666666.67"}.items()), "Fictional median evaluation changed")
        lookup = objects["median-lookup"]
        require(all(lookup[key] == value for key, value in {
            "status": "ok", "estimate_eur": "15000000.00", "reference_eur": "18000000.00",
            "reference_valuation_date": "2026-06-10", "signed_gap_eur": "-3000000.00"}.items()), "Fictional lookup changed")
        if mode == "model":
            comparison = objects["comparison"]
            require(comparison["paired_player_seasons"] == [
                {"player_id": f"fictional-r{number:02}", "season": "2025/26"} for number in (1, 4, 6, 8)],
                "Fictional paired keys changed")
            require(comparison["paired_row_count"] == 4 and
                    comparison["models"]["median"]["mean_absolute_error_eur"] == "5250000.00" and
                    comparison["models"]["ridge"]["mean_absolute_error_eur"] == objects["ridge-evaluate"]["mean_absolute_error_eur"],
                    "Fictional comparison changed")
            require(objects["ridge-lookup"]["status"] == "ok" and
                    objects["ridge-lookup"]["reference_eur"] == "36000000.00", "Fictional Ridge lookup failed")
        else:
            for arguments in model_cases.values():
                for prefix in (module, [console]):
                    for format_args in ([[], ["--format", "json"]] if versioned else [[]]):
                        run(prefix, [*arguments, *format_args], 2, 'pip install ".[model]"')
            print("Actual missing model extra: evaluate/compare/lookup return 2 with empty stdout", flush=True)
        for prefix in (module, [console]):
            run(prefix, args("lookup", small, "--player-id", "missing"), 2, "Player-season not found")
        for number, prefix in enumerate((module, [console])):
            source = ROOT / "examples" / small
            validated = json.loads(run(prefix, ["validate", "--input", source]))
            require(validated["status"] == "valid" and validated["row_count"] == 10,
                    "Installed offline validation failed")
            discovered = json.loads(run(prefix, ["players", "--input", source, "--season", "2025/26", "--name", "ARLO"]))
            require(discovered["match_count"] == 1 and discovered["players"][0]["player_id"] == "fictional-001",
                    "Installed stable-key discovery failed")
            no_match = json.loads(run(prefix, ["players", "--input", source, "--name", "absent-name"]))
            require(no_match["match_count"] == 0 and no_match["players"] == [], "Installed no-match discovery failed")
            destination = cwd / f"saved-median-{number}"
            saved = run(prefix, args("evaluate", small, "--format", "json", "--save-run", destination))
            require(json.loads(saved)["models"]["median"]["mean_absolute_error_eur"] == "1666666.67",
                    "Saving changed evaluation stdout")
            verified = json.loads(run(prefix, ["verify-run", "--run", destination]))
            require(verified["status"] == "verified", "Installed saved-run verification failed")
            saved_lookup = json.loads(run(prefix, ["lookup-run", "--run", destination, "--season", "2025/26",
                                                   "--player-id", "fictional-001"]))
            require(saved_lookup["estimate_eur"] == "15000000.00" and saved_lookup["signed_gap_eur"] == "-3000000.00",
                    "Installed saved-key lookup changed values")
            report_path = cwd / f"workspace-{number}"
            report_result = json.loads(run(prefix, ["report", "--run", destination, "--output", report_path,
                                                   "--context", ROOT / "examples" / "fictional_context.json"]))
            require(report_result["currency"] == "EUR" and report_result["status"] == "created",
                    "Installed report command failed")
            require((report_path / "index.html").is_file() and (report_path / "assets" / "workspace.js").is_file(),
                    "Installed report omitted local presentation assets")
            html = (report_path / "index.html").read_text(encoding="utf-8")
            require("24000000.00" in html and "Fictional club announcement" in html,
                    "Installed report lost qualified supplementary fee context")
            require(str(ROOT) not in html and "Content-Security-Policy" in html,
                    "Report leaked a source path or omitted CSP")
            run(prefix, ["report", "--run", destination, "--output", report_path], 2, "exists")
            run(prefix, args("evaluate", small, "--save-run", destination), 2, "already exists")
            result_path = destination / "result.json"
            result_data = json.loads(result_path.read_text(encoding="utf-8"))
            result_data["players"][0]["player_name"] = "Altered fictional name"
            result_path.write_text(json.dumps(result_data), encoding="utf-8")
            run(prefix, ["verify-run", "--run", destination], 2, "digest mismatch")
            rejected = cwd / f"rejected-{number}"
            run(prefix, ["report", "--run", destination, "--output", rejected], 2, "digest mismatch")
            require(not rejected.exists(), "Report verification failure published an output")
            if mode == "model":
                comparison_path = cwd / f"saved-comparison-{number}"
                run(prefix, args("evaluate", large, "--compare", "--save-run", comparison_path))
                require(json.loads(run(prefix, ["verify-run", "--run", comparison_path]))["models"] == ["median", "ridge"],
                        "Installed comparison verification failed")
                run(prefix, ["report", "--run", comparison_path, "--output", cwd / f"comparison-workspace-{number}"])
                saved_ridge = json.loads(run(prefix, ["lookup-run", "--run", comparison_path, "--season", "2025/26",
                                                     "--player-id", "fictional-r08", "--model", "ridge"]))
                require(saved_ridge["reference_eur"] == "36000000.00" and saved_ridge["status"] == "ok",
                        "Installed saved Ridge lookup failed")
            else:
                run(prefix, args("evaluate", large, "--compare", "--save-run", cwd / f"missing-extra-{number}"),
                    2, 'pip install ".[model]"')
        print("Installed discovery and saved runs: validate, filter, save, verify, lookup, overwrite and tamper checks passed", flush=True)
    print(f"Installed wheel: {commands} commands passed outside checkout; versioned JSON present: {versioned}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("check", choices=("source", "wheel", "distributions"))
    parser.add_argument("--mode", choices=("base", "model"), required=True)
    args = parser.parse_args()
    if args.check == "distributions":
        wheel_contents()
        sdist_contents()
    else:
        {"source": source, "wheel": wheel}[args.check](args.mode)


if __name__ == "__main__":
    main()
