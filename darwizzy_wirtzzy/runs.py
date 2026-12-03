"""Shared calculation and immutable, integrity-checked plain-data runs."""

import csv
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
from importlib import metadata
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import tempfile
import unicodedata

from . import baseline
from .baseline import FIELDS, InputError, PlayerSeason, error_metrics, money, split
from .discovery import player_record

SCHEMA_VERSION = 1
MAX_BYTES = 64 * 1024 * 1024
KEY_FIELDS = ("player_id", "season")
METRICS = ("mean_absolute_error_eur", "median_absolute_error_eur", "mean_signed_error_eur")
COMPUTATION_MODULES = {"__init__.py", "__main__.py", "baseline.py", "cli.py", "discovery.py",
                       "output.py", "regression.py", "runs.py"}


def _identity_text(value) -> bool:
    return (isinstance(value, str) and 1 <= len(value) <= 128 and bool(value.strip())
            and not any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value))


def canonical(value) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                          separators=(",", ":")).encode("ascii")
    except (ValueError, TypeError, RecursionError) as error:
        raise InputError("Run contains unsupported or nonfinite JSON values") from error


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def _key(row: PlayerSeason) -> tuple[str, str]:
    return row.player_id, row.season


def _keys(rows: list[PlayerSeason]) -> list[dict]:
    return [{"player_id": row.player_id, "season": row.season} for row in rows]


def _coverage(training, holdout, season):
    positions = {row.position for row in training}
    return {
        "evaluation_season": season, "training_seasons": sorted({row.season for row in training}),
        "training_row_count": len(training), "holdout_row_count": len(holdout),
        "skipped_zero_minutes": sum(row.minutes == 0 for row in holdout),
        "skipped_unseen_position": sum(row.minutes > 0 and row.position not in positions for row in holdout),
        "positions_without_training": sorted({row.position for row in holdout} - positions),
    }


def _groups(holdout, scored, paired, estimates):
    dimensions = {
        "club": lambda row: row.club,
        "position": lambda row: row.position,
        "age": lambda row: "under_23" if row.age_at_cutoff < 23 else "23_to_29" if row.age_at_cutoff < 30 else "30_plus",
        "minutes": lambda row: "zero" if row.minutes == 0 else "1_to_899" if row.minutes < 900 else "900_to_1799" if row.minutes < 1800 else "1800_plus",
    }
    scored_keys, paired_keys = {_key(row) for row in scored}, {_key(row) for row in paired}
    result = {}
    for dimension, group_for in dimensions.items():
        groups = {}
        for row in holdout:
            groups.setdefault(group_for(row), []).append(row)
        result[dimension] = []
        for group, candidates in sorted(groups.items()):
            selected = [row for row in candidates if _key(row) in scored_keys]
            comparison = [row for row in candidates if _key(row) in paired_keys]
            result[dimension].append({
                "group": group, "candidate_row_count": len(candidates), "scored_row_count": len(selected),
                "paired_row_count": len(comparison), "metrics": error_metrics(selected, estimates),
                "paired_metrics": error_metrics(comparison, estimates),
            })
    return result


def _result(training, holdout, season, requested, predictions, medians):
    """Build every presentation of a run from the same unrounded estimates."""
    paired = [row for row in holdout if all(_key(row) in predictions[name] for name in requested)]
    training_ids = {row.player_id for row in training}
    models = {}
    with localcontext() as context:
        context.prec = 330
        for name in requested:
            estimates = predictions[name]
            scored = [row for row in holdout if _key(row) in estimates]
            unseen = [row for row in paired if row.player_id not in training_ids]
            misses = sorted(paired, key=lambda row: (-abs(estimates[_key(row)] - row.reference_eur), row.player_id))[:10]
            settings = ({"estimator": "position_median"} if name == "median" else
                        {"estimator": "ridge", "alpha": 1.0, "features": ["age_at_cutoff", "minutes", "goals", "assists", "position"],
                         "target": "log_reference_eur", "preprocessing": "training_only"})
            models[name] = {
                "settings": settings, "scored_row_count": len(scored), "paired_row_count": len(paired),
                "metrics": error_metrics(scored, estimates), "paired_metrics": error_metrics(paired, estimates),
                "subgroups": _groups(holdout, scored, paired, estimates),
                "largest_misses": [{"player_id": row.player_id, "season": row.season, "player_name": row.player_name,
                                    "signed_gap_eur": money(estimates[_key(row)] - row.reference_eur),
                                    "absolute_error_eur": money(abs(estimates[_key(row)] - row.reference_eur))} for row in misses],
                "training_id_overlap_count": sum(row.player_id in training_ids for row in paired),
                "unseen_to_fit": {"scored_row_count": len(unseen), "metrics": error_metrics(unseen, estimates)},
            }
        players = []
        for row in holdout:
            details = {}
            for name in requested:
                value = predictions[name].get(_key(row))
                details[name] = {
                    "status": "zero_minutes" if row.minutes == 0 else "ok" if value is not None else "no_training_for_position",
                    "estimate_eur": money(value) if value is not None else None,
                    "estimate_unrounded_eur": str(value) if value is not None else None,
                    "signed_gap_eur": money(value - row.reference_eur) if value is not None else None,
                }
            players.append({**player_record(row), "predictions": details})
    coverage = _coverage(training, holdout, season)
    if len(requested) == 2:
        evaluation = {
            **coverage, "model": "comparison", "paired_row_count": len(paired), "paired_player_seasons": _keys(paired),
            "skipped_reasons": {"zero_minutes": coverage["skipped_zero_minutes"],
                                "no_training_for_position": coverage["skipped_unseen_position"]},
            "models": {name: {"eligible_row_count": len(predictions[name]), "paired_row_count": len(paired),
                              **models[name]["paired_metrics"], **({"alpha": 1.0} if name == "ridge" else {})} for name in requested},
        }
    elif requested == ("ridge",):
        evaluation = {**coverage, "model": "ridge", "ridge_alpha": 1.0,
                      "features": models["ridge"]["settings"]["features"], "target": "log_reference_eur",
                      "evaluated_row_count": len(predictions["ridge"]), **models["ridge"]["metrics"]}
    else:
        evaluation = {**coverage, "evaluated_row_count": len(predictions["median"]),
                      "position_medians_eur": {name: money(value) for name, value in medians.items()},
                      **models["median"]["metrics"]}
    return {
        "schema_version": SCHEMA_VERSION, "currency": "EUR", "evaluation_season": season,
        "players": players, "models": models, "paired_keys": _keys(paired), "evaluation": evaluation,
        "position_medians_eur": {name: str(value) for name, value in medians.items()},
        "coverage": {"basis": "input_csv", "training_row_count": len(training), "holdout_row_count": len(holdout),
                     "paired_row_count": len(paired), "zero_minutes_count": coverage["skipped_zero_minutes"],
                     "unsupported_position_count": coverage["skipped_unseen_position"]},
        "limitations": ["Retrospective prediction of published market-value references, not transfer sale prices.",
                        "Only the supplied CSV rows are counted; provider acquisition coverage is not inferred.",
                        "Recorded reference dates do not verify first publication or revision timing.",
                        "Observed development comparisons do not establish prospective or league-wide accuracy."],
    }


def calculate(rows: list[PlayerSeason], season: str, models=("median",)) -> dict:
    """Fit each requested estimator once, then reuse its predictions everywhere."""
    requested = tuple(name for name in ("median", "ridge") if name in models)
    if len(requested) != len(models) or not requested:
        raise InputError("Run models must be median, ridge, or both without duplicates")
    medians = {}
    if "median" in requested:
        medians, training, holdout = baseline.fit(rows, season)
    else:
        training, holdout = split(rows, season)
    predictions = {}
    if "median" in requested:
        predictions["median"] = {_key(row): medians[row.position] for row in holdout
                                 if row.minutes > 0 and row.position in medians}
    if "ridge" in requested:
        from . import regression
        predictions["ridge"] = regression.fit_training(training).predict(holdout)
    return _result(training, holdout, season, requested, predictions, medians)


def _implementation():
    package = Path(__file__).parent
    hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
              for path in sorted(package.glob("*.py"))}
    try:
        version = metadata.version("darwizzy-wirtzzy")
    except metadata.PackageNotFoundError:
        version = "0.1.0"
    return {"package_version": version, "source_sha256": digest(hashes), "module_sha256": hashes}


def build_run(rows: list[PlayerSeason], season: str, models=("median",), *, input_sha256=None) -> dict:
    """Build a portable run in memory; no fitted object is serialized."""
    result = calculate(rows, season, models)
    training, holdout = split(rows, season)
    inputs = [player_record(row) for row in sorted(rows, key=lambda row: (row.season, row.player_id))]
    packages = {}
    for name in ("scikit-learn", "numpy", "scipy") if "ridge" in models else ():
        packages[name] = metadata.version(name)
    manifest = {
        "schema_version": SCHEMA_VERSION, "created_at": datetime.now(timezone.utc).isoformat(), "currency": "EUR",
        "input_sha256": input_sha256, "canonical_input_sha256": digest(inputs), "result_sha256": digest(result),
        "implementation": _implementation(),
        "environment": {"python": platform.python_version(), "implementation": platform.python_implementation(),
                        "platform": sys.platform, "packages": packages},
        "settings": {"evaluation_season": season, "models": list(result["models"]), "ridge_alpha": 1.0,
                     "money_rounding": "ROUND_HALF_UP", "metric_predictions": "unrounded_decimal", "numerical_tolerance": "1e-8 relative"},
        "split": {"training_keys": _keys(training), "holdout_keys": _keys(holdout), "paired_keys": result["paired_keys"]},
    }
    manifest["manifest_sha256"] = digest(manifest)
    return {"schema_version": SCHEMA_VERSION, "manifest": manifest, "result": result, "input": inputs}


def _json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError(f"Duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _read_json(path: Path):
    if path.is_symlink() or not path.is_file():
        raise InputError(f"Run file {path.name} must be a regular file")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise InputError(f"Run file {path.name} exceeds the 64 MiB limit")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_json_object,
                          parse_constant=lambda value: (_ for _ in ()).throw(InputError("Nonfinite JSON is not permitted")))
    except (ValueError, RecursionError, UnicodeError) as error:
        raise InputError(f"Invalid run JSON in {path.name}") from error


def _input_rows(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 100000:
        raise InputError("Run input must contain 1 to 100000 rows")
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=FIELDS)
    writer.writeheader()
    for row in value:
        if not isinstance(row, dict) or set(row) != set(FIELDS):
            raise InputError("Run input row has an invalid schema")
        for field in FIELDS:
            expected = int if field in {"age_at_cutoff", "minutes", "goals", "assists"} else str
            if type(row[field]) is not expected:
                raise InputError(f"Run input field {field} has an invalid type")
        writer.writerow(row)
    stream.seek(0)
    rows = baseline.load_stream(stream)
    if [player_record(row) for row in rows] != value:
        raise InputError("Run input is not canonical")
    return rows


def verify_run(run: dict) -> dict:
    """Check schema, digests and semantic consistency without fitting or networking."""
    try:
        if not isinstance(run, dict) or set(run) != {"schema_version", "manifest", "result", "input"} or type(run["schema_version"]) is not int or run["schema_version"] != 1:
            raise InputError("Unsupported saved-run schema")
        manifest, result, inputs = run["manifest"], run["result"], run["input"]
        expected = {"schema_version", "created_at", "currency", "input_sha256", "canonical_input_sha256", "result_sha256",
                    "implementation", "environment", "settings", "split", "manifest_sha256"}
        if not isinstance(manifest, dict) or set(manifest) != expected or type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1 or manifest["currency"] != "EUR":
            raise InputError("Invalid run manifest schema")
        for name in ("canonical_input_sha256", "result_sha256", "manifest_sha256"):
            if not isinstance(manifest[name], str) or re.fullmatch("[0-9a-f]{64}", manifest[name]) is None:
                raise InputError(f"Invalid manifest {name}")
        if manifest["input_sha256"] is not None and (not isinstance(manifest["input_sha256"], str) or re.fullmatch("[0-9a-f]{64}", manifest["input_sha256"]) is None):
            raise InputError("Invalid manifest input_sha256")
        if digest({key: value for key, value in manifest.items() if key != "manifest_sha256"}) != manifest["manifest_sha256"]:
            raise InputError("Run manifest digest mismatch")
        if digest(inputs) != manifest["canonical_input_sha256"] or digest(result) != manifest["result_sha256"]:
            raise InputError("Run input or result digest mismatch")
        moment = datetime.fromisoformat(manifest["created_at"])
        if moment.tzinfo is None or moment.utcoffset().total_seconds() != 0:
            raise InputError("Run timestamp must be timezone-aware UTC")
        settings = manifest["settings"]
        if set(settings) != {"evaluation_season", "models", "ridge_alpha", "money_rounding", "metric_predictions", "numerical_tolerance"} or settings["models"] not in (["median"], ["ridge"], ["median", "ridge"]) or type(settings["ridge_alpha"]) not in {int, float} or settings["ridge_alpha"] != 1.0 or settings["money_rounding"] != "ROUND_HALF_UP" or settings["metric_predictions"] != "unrounded_decimal" or settings["numerical_tolerance"] != "1e-8 relative":
            raise InputError("Unsupported saved-run settings")
        implementation = manifest["implementation"]
        if set(implementation) != {"package_version", "source_sha256", "module_sha256"} or not _identity_text(implementation["package_version"]) or not isinstance(implementation["module_sha256"], dict):
            raise InputError("Invalid implementation identity")
        if not COMPUTATION_MODULES <= set(implementation["module_sha256"]):
            raise InputError("Implementation identity is missing required computation modules")
        if digest(implementation["module_sha256"]) != implementation["source_sha256"] or any(not re.fullmatch(r"[a-z_]+\.py", name) or not isinstance(value, str) or re.fullmatch("[0-9a-f]{64}", value) is None for name, value in implementation["module_sha256"].items()):
            raise InputError("Invalid implementation digest")
        environment = manifest["environment"]
        if set(environment) != {"python", "implementation", "platform", "packages"} or not all(_identity_text(environment[name]) for name in ("python", "implementation", "platform")) or not isinstance(environment["packages"], dict) or set(environment["packages"]) != ({"scikit-learn", "numpy", "scipy"} if "ridge" in settings["models"] else set()) or not all(_identity_text(value) for value in environment["packages"].values()):
            raise InputError("Invalid environment identity")
        rows = _input_rows(inputs)
        training, holdout = split(rows, settings["evaluation_season"])
        requested = tuple(settings["models"])
        if not isinstance(result, dict) or not isinstance(result.get("players"), list) or len(result["players"]) != len(holdout):
            raise InputError("Invalid run player rows")
        predictions = {name: {} for name in requested}
        for raw, row in zip(result["players"], holdout):
            if not isinstance(raw, dict) or set(raw) != set(FIELDS) | {"predictions"} or {field: raw[field] for field in FIELDS} != player_record(row) or not isinstance(raw["predictions"], dict) or set(raw["predictions"]) != set(requested):
                raise InputError("Invalid run player identity or prediction schema")
            for name in requested:
                prediction = raw["predictions"][name]
                if not isinstance(prediction, dict) or set(prediction) != {"status", "estimate_eur", "estimate_unrounded_eur", "signed_gap_eur"}:
                    raise InputError("Invalid prediction schema")
                amount = prediction["estimate_unrounded_eur"]
                if amount is not None:
                    if not isinstance(amount, str) or len(amount) > 1024:
                        raise InputError("Invalid unrounded estimate")
                    value = Decimal(amount)
                    if not value.is_finite() or not Decimal("0.005") <= value <= Decimal("1.7976931348623157e308"):
                        raise InputError("Nonfinite or out-of-range saved estimate")
                    predictions[name][_key(row)] = value
        positions = sorted({row.position for row in training})
        medians = {}
        if "median" in requested:
            raw_medians = result.get("position_medians_eur")
            if not isinstance(raw_medians, dict) or set(raw_medians) != set(positions):
                raise InputError("Invalid saved position medians")
            medians = {position: Decimal(value) for position, value in raw_medians.items()}
            if any(not value.is_finite() or not 0 < value <= Decimal("1000000000000") for value in medians.values()):
                raise InputError("Invalid saved position median value")
        if "median" in requested and any(value != medians[row.position] for row in holdout
                                         if (value := predictions["median"].get(_key(row))) is not None):
            raise InputError("Saved median predictions do not match position medians")
        expected_result = _result(training, holdout, settings["evaluation_season"], requested, predictions, medians)
        if canonical(result) != canonical(expected_result):
            raise InputError("Saved result does not match its predictions, rows or metrics")
        paired = expected_result["paired_keys"]
        if canonical(manifest["split"]) != canonical({"training_keys": _keys(training), "holdout_keys": _keys(holdout), "paired_keys": paired}):
            raise InputError("Saved split or paired keys do not match input")
        # Supported roles and positive minutes cannot be silently omitted from scoring.
        expected_keys = {_key(row) for row in holdout if row.minutes > 0 and row.position in positions}
        if any(set(values) != expected_keys for values in predictions.values()):
            raise InputError("Saved predictions do not match eligible input keys")
        return run
    except InputError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, InvalidOperation, OverflowError, RecursionError) as error:
        raise InputError("Invalid saved-run structure or values") from error


def save_run(run: dict, path: str | Path) -> Path:
    """Publish a complete new directory; an existing destination is never replaced."""
    verify_run(run)
    destination = Path(path).absolute()
    if destination.exists() or destination.is_symlink():
        raise InputError("Run output already exists; choose a new directory")
    if not destination.parent.is_dir() or destination.parent.is_symlink():
        raise InputError("Run output parent must be an existing regular directory")
    payloads = {filename: canonical(value) + b"\n" for filename, value in
                (("manifest.json", run["manifest"]), ("result.json", run["result"]), ("input.json", run["input"]))}
    for filename, payload in payloads.items():
        if len(payload) > MAX_BYTES:
            raise InputError(f"Saved {filename} exceeds the 64 MiB limit; reduce the input")
    stage = Path(tempfile.mkdtemp(prefix=".valuation-run-", dir=destination.parent))
    try:
        for filename, payload in payloads.items():
            with (stage / filename).open("xb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
        # A sibling lock serializes publishers of this destination. Only the
        # complete staged directory becomes visible to readers.
        lock = destination.parent / (".valuation-lock-" + hashlib.sha256(destination.name.encode()).hexdigest())
        lock.mkdir()
        try:
            if destination.exists() or destination.is_symlink():
                raise InputError("Run output already exists; choose a new directory")
            os.rename(stage, destination)
        finally:
            lock.rmdir()
    except FileExistsError as error:
        raise InputError("Run output is locked or already exists; choose a new directory") from error
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return destination


def load_run(path: str | Path) -> dict:
    root = Path(path)
    if root.is_symlink() or not root.is_dir():
        raise InputError("Saved run must be a regular directory")
    if {entry.name for entry in root.iterdir()} != {"manifest.json", "result.json", "input.json"}:
        raise InputError("Saved run must contain exactly manifest.json, result.json and input.json")
    return verify_run({"schema_version": SCHEMA_VERSION, "manifest": _read_json(root / "manifest.json"),
                       "result": _read_json(root / "result.json"), "input": _read_json(root / "input.json")})


def lookup_run(path: str | Path, player_id: str, season: str, model: str = "median") -> dict:
    """Look up a saved stable key without fitting an estimator."""
    baseline.season_start(season)
    run = load_run(path)
    if model not in run["result"]["models"]:
        raise InputError(f"Saved run does not include {model}; create a run with that estimator")
    player = next((row for row in run["result"]["players"] if row["player_id"] == player_id and row["season"] == season), None)
    if player is None:
        raise InputError(f"Player-season not found in saved results: {player_id} / {season}")
    prediction = player["predictions"][model]
    return {
        "schema_version": 1, "command": "lookup-run", "currency": "EUR", "model": model,
        **{field: player[field] for field in ("player_id", "player_name", "season", "club", "position", "reference_eur", "reference_valuation_date")},
        **{field: prediction[field] for field in ("status", "estimate_eur", "signed_gap_eur")},
        "manifest_sha256": run["manifest"]["manifest_sha256"],
    }
