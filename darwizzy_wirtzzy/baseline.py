"""Strict CSV input and a chronological median-by-position baseline."""

import csv
import hashlib
import io
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from pathlib import Path
import re
import unicodedata
from statistics import median

FIELDS = (
    "player_id", "player_name", "season", "club", "position", "age_at_cutoff",
    "minutes", "goals", "assists", "feature_cutoff_date", "reference_valuation_date",
    "reference_eur",
)
POSITIONS = {"Goalkeeper", "Defender", "Midfielder", "Forward"}


class InputError(ValueError):
    """A dataset or requested experiment cannot be used safely."""


def season_start(value: str) -> int:
    match = re.fullmatch(r"([0-9]{4})/([0-9]{2})", value)
    if not match or int(match[2]) != (int(match[1]) + 1) % 100:
        raise InputError(f"Invalid season {value!r}; expected YYYY/YY, such as 2025/26")
    year = int(match[1])
    if not 1 <= year <= 9998:
        raise InputError("Season year must be between 0001 and 9998")
    return year


@dataclass(frozen=True)
class PlayerSeason:
    player_id: str
    player_name: str
    season: str
    club: str
    position: str
    age_at_cutoff: int
    minutes: int
    goals: int
    assists: int
    feature_cutoff_date: date
    reference_valuation_date: date
    reference_eur: Decimal


def _integer(value: str, field: str) -> int:
    if not re.fullmatch(r"[0-9]+", value):
        raise InputError(f"{field} must be a nonnegative integer")
    try:
        if len(value) > 4000:
            raise ValueError("integer length")
        return int(value)
    except ValueError as error:
        raise InputError(f"{field} exceeds the supported integer range") from error


def _date(value: str, field: str) -> date:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise InputError(f"{field} must use YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise InputError(f"{field} is not a valid date") from error


def read_input(path: str | Path) -> tuple[list[PlayerSeason], str]:
    """Validate and hash exactly the same bounded input bytes."""
    with Path(path).open("rb") as stream:
        data = stream.read(64 * 1024 * 1024 + 1)
    if len(data) > 64 * 1024 * 1024:
        raise InputError("CSV exceeds the 64 MiB input limit")
    try:
        rows = load_stream(io.StringIO(data.decode("utf-8-sig"), newline=""))
    except csv.Error as error:
        raise InputError(f"CSV parsing failed: {error}") from error
    return rows, hashlib.sha256(data).hexdigest()


def load_csv(path: str | Path) -> list[PlayerSeason]:
    """Read a bounded UTF-8 CSV without fitting or making network requests."""
    return read_input(path)[0]


def load_stream(stream) -> list[PlayerSeason]:
    """Apply the same contract to a file or an in-memory replay."""
    rows = []
    seen = set()
    reader = csv.DictReader(stream, strict=True)
    headers = reader.fieldnames or []
    if len(headers) != len(set(headers)) or set(headers) != set(FIELDS):
        raise InputError("CSV headers must contain each required field exactly once: " + ", ".join(FIELDS))
    for raw in reader:
        try:
            if None in raw:
                raise InputError("Each row must match the header; unexpected extra fields")
            missing = [field for field in FIELDS if raw[field] is None or not raw[field].strip()]
            if missing:
                raise InputError("Required fields missing or empty: " + ", ".join(missing))
            row = {field: raw[field].strip() for field in FIELDS}
            for field in ("player_id", "player_name", "club", "position", "season"):
                if len(row[field]) > 512 or any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} and char not in "\n\r\t" for char in raw[field]):
                    raise InputError(f"{field} must have at most 512 characters and no unsafe control characters")
            for field in ("feature_cutoff_date", "reference_valuation_date", "reference_eur"):
                if len(row[field]) > 128:
                    raise InputError(f"{field} exceeds the 128-character limit")
            if len(rows) >= 100000:
                raise InputError("CSV exceeds the 100000-row input limit")
            year = season_start(row["season"])
            key = (row["player_id"], row["season"])
            if key in seen:
                raise InputError(f"Duplicate player-season key: {key[0]} / {key[1]}")
            if row["position"] not in POSITIONS:
                raise InputError("position must be Goalkeeper, Defender, Midfielder or Forward")
            counts = {field: _integer(row[field], field) for field in ("age_at_cutoff", "minutes", "goals", "assists")}
            if counts["age_at_cutoff"] > 100:
                raise InputError("age_at_cutoff must be between 0 and 100")
            cutoff = _date(row["feature_cutoff_date"], "feature_cutoff_date")
            reference_date = _date(row["reference_valuation_date"], "reference_valuation_date")
            if not date(year, 7, 1) <= cutoff <= date(year + 1, 6, 30):
                raise InputError("feature_cutoff_date must fall within the July–June season")
            if reference_date <= cutoff:
                raise InputError("reference_valuation_date must be strictly after feature_cutoff_date")
            try:
                amount = Decimal(row["reference_eur"])
            except InvalidOperation as error:
                raise InputError("reference_eur must be a positive finite EUR amount") from error
            if not amount.is_finite() or amount <= 0 or amount > Decimal("1000000000000") or amount != amount.quantize(Decimal("0.01")):
                raise InputError("reference_eur must be positive, at most 1 trillion, and have at most two decimal places")
            rows.append(PlayerSeason(
                row["player_id"], row["player_name"], row["season"], row["club"], row["position"],
                **counts, feature_cutoff_date=cutoff, reference_valuation_date=reference_date, reference_eur=amount,
            ))
            seen.add(key)
        except InputError as error:
            raise InputError(f"CSV line {reader.line_num}: {error}") from error
    if not rows:
        raise InputError("CSV contains no player-season rows")
    return sorted(rows, key=lambda row: (row.season, row.player_id))


def money(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f")


def split(rows: list[PlayerSeason], evaluation_season: str) -> tuple[list[PlayerSeason], list[PlayerSeason]]:
    """Select historical labels available at the earliest holdout feature cutoff."""
    year = season_start(evaluation_season)
    holdout = [row for row in rows if row.season == evaluation_season]
    if not holdout:
        raise InputError(f"No holdout rows for season {evaluation_season}")
    available_at = min(row.feature_cutoff_date for row in holdout)
    training = [row for row in rows if season_start(row.season) < year and row.minutes > 0
                and row.reference_valuation_date <= available_at]
    if not training:
        raise InputError("No positive-minute training rows from earlier seasons with references available at the evaluation cutoff")
    return sorted(training, key=lambda row: (row.season, row.player_id)), sorted(holdout, key=lambda row: row.player_id)


def fit(rows: list[PlayerSeason], evaluation_season: str) -> tuple[dict[str, Decimal], list[PlayerSeason], list[PlayerSeason]]:
    training, holdout = split(rows, evaluation_season)
    estimates = {position: median([row.reference_eur for row in training if row.position == position])
                 for position in sorted({row.position for row in training})}
    return estimates, training, holdout


def error_metrics(scored: list[PlayerSeason], estimates: dict[tuple[str, str], Decimal]) -> dict:
    """Summarize unrounded estimates; signed error is estimate minus reference."""
    names = ("mean_absolute_error_eur", "median_absolute_error_eur", "mean_signed_error_eur")
    if not scored:
        return dict.fromkeys(names)
    with localcontext() as context:
        context.prec = 330  # Preserve finite Ridge estimates through EUR-cent formatting.
        signed = [estimates[(row.player_id, row.season)] - row.reference_eur for row in scored]
        absolute = [abs(error) for error in signed]
        return {
            "mean_absolute_error_eur": money(sum(absolute) / len(absolute)),
            "median_absolute_error_eur": money(median(absolute)),
            "mean_signed_error_eur": money(sum(signed) / len(signed)),
        }


def evaluate(rows: list[PlayerSeason], evaluation_season: str) -> dict:
    from .runs import calculate
    return calculate(rows, evaluation_season)["evaluation"]


def lookup(rows: list[PlayerSeason], player_id: str, season: str) -> dict:
    season_start(season)
    row = next((row for row in rows if row.player_id == player_id and row.season == season), None)
    if row is None:
        raise InputError(f"Player-season not found: {player_id} / {season}")
    estimates, _, _ = fit(rows, season)
    estimate = estimates.get(row.position) if row.minutes > 0 else None
    status = "zero_minutes" if row.minutes == 0 else ("ok" if estimate is not None else "no_training_for_position")
    return {
        "player_id": row.player_id, "player_name": row.player_name, "season": row.season,
        "club": row.club, "position": row.position, "status": status,
        "estimate_eur": money(estimate) if estimate is not None else None,
        "reference_eur": money(row.reference_eur),
        "reference_valuation_date": row.reference_valuation_date.isoformat(),
        "signed_gap_eur": money(estimate - row.reference_eur) if estimate is not None else None,
    }
