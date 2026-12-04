"""Local commands. All input comes from specified files; no networking."""

import argparse
import csv
import json
import sys

from .baseline import InputError, POSITIONS, evaluate, read_input, lookup
from .output import encode_result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="darwizzy-wirtzzy", description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("evaluate", "lookup", "validate", "players"):
        command = actions.add_parser(action)
        command.add_argument("--input", required=True, help="Player-season CSV path")
        if action in ("evaluate", "lookup"):
            command.add_argument("--season", required=True, help="Held-out season in YYYY/YY format")
            command.add_argument("--model", choices=("median", "ridge"), default="median", help="Estimator; Ridge needs the model extra")
            command.add_argument("--format", choices=("legacy", "json"), default="legacy",
                                 help="Output contract: original unversioned JSON (default), or versioned JSON")
        if action == "evaluate":
            command.add_argument("--compare", action="store_true", help="Compare median and Ridge on the same holdout keys")
            command.add_argument("--save-run", metavar="DIRECTORY", help="Save an immutable run in a new directory")
        if action == "lookup":
            command.add_argument("--player-id", required=True, help="Stable player ID")
        if action == "players":
            command.add_argument("--name", default="", help="Case-insensitive name substring; IDs disambiguate duplicate names")
            command.add_argument("--club", default="", help="Case-insensitive exact club name")
            command.add_argument("--position", choices=sorted(POSITIONS), default="")
            command.add_argument("--season", default="", help="Exact season in YYYY/YY format")
    verify = actions.add_parser("verify-run", help="Verify saved input, metadata and results without fitting")
    verify.add_argument("--run", required=True, help="Saved run directory")
    saved_lookup = actions.add_parser("lookup-run", help="Look up a stable key in verified saved results without fitting")
    saved_lookup.add_argument("--run", required=True, help="Saved run directory")
    saved_lookup.add_argument("--player-id", required=True, help="Stable player ID")
    saved_lookup.add_argument("--season", required=True, help="Saved evaluation season")
    saved_lookup.add_argument("--model", choices=("median", "ridge"), default="median")
    report = actions.add_parser("report", help="Create a local browser workspace from verified saved results")
    report.add_argument("--run", required=True, help="Saved run directory; never refits a model")
    report.add_argument("--output", required=True, help="New report directory in an existing parent")
    report.add_argument("--context", help="Optional local verified portrait, coverage and transfer-context JSON")
    args = parser.parse_args(argv)
    if args.action == "evaluate" and args.compare and args.model != "median":
        parser.error("--compare evaluates both models; omit --model")
    try:
        if args.action == "report":
            from .report import generate_report
            output = json.dumps(generate_report(args.run, args.output, args.context), sort_keys=True, ensure_ascii=True, allow_nan=False)
        elif args.action == "lookup-run":
            from .runs import lookup_run
            output = json.dumps(lookup_run(args.run, args.player_id, args.season, args.model), sort_keys=True, ensure_ascii=True, allow_nan=False)
        elif args.action == "verify-run":
            from .runs import load_run
            run = load_run(args.run)
            result = {"schema_version": 1, "command": "verify-run", "currency": "EUR", "status": "verified",
                      "manifest_sha256": run["manifest"]["manifest_sha256"],
                      "result_sha256": run["manifest"]["result_sha256"],
                      "evaluation_season": run["result"]["evaluation_season"],
                      "models": list(run["result"]["models"])}
            output = json.dumps(result, sort_keys=True, ensure_ascii=True, allow_nan=False)
        else:
            rows, raw_digest = read_input(args.input)
            if args.action in ("validate", "players"):
                from . import discovery
                result = discovery.validate(rows) if args.action == "validate" else discovery.players(
                    rows, name=args.name, club=args.club, position=args.position, season=args.season)
                output = json.dumps(result, sort_keys=True, ensure_ascii=True, allow_nan=False)
            else:
                run = None
                if args.action == "evaluate" and args.save_run:
                    from .runs import build_run
                    requested = ("median", "ridge") if args.compare else (args.model,)
                    run = build_run(rows, args.season, requested, input_sha256=raw_digest)
                    result = run["result"]["evaluation"]
                elif args.model == "ridge" or (args.action == "evaluate" and args.compare):
                    from . import regression
                    if args.action == "lookup":
                        result = regression.lookup(rows, args.player_id, args.season)
                    else:
                        result = regression.compare(rows, args.season) if args.compare else regression.evaluate(rows, args.season)
                else:
                    result = evaluate(rows, args.season) if args.action == "evaluate" else lookup(rows, args.player_id, args.season)
                output = encode_result(result, args.action, args.model, args.format)
                if run is not None:
                    from .runs import save_run
                    save_run(run, args.save_run)
    except (InputError, OSError, UnicodeError, csv.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(output)
    return 0
