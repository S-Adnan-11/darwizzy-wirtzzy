"""Offline preflight and deterministic stable-key discovery."""

from .baseline import FIELDS, PlayerSeason, money, season_start


def player_record(row: PlayerSeason) -> dict:
    """Plain data with ISO dates and decimal-string EUR cents."""
    result = {field: getattr(row, field) for field in FIELDS}
    result["feature_cutoff_date"] = row.feature_cutoff_date.isoformat()
    result["reference_valuation_date"] = row.reference_valuation_date.isoformat()
    result["reference_eur"] = money(row.reference_eur)
    return result


def validate(rows: list[PlayerSeason]) -> dict:
    return {
        "schema_version": 1, "command": "validate", "currency": "EUR", "status": "valid",
        "row_count": len(rows), "player_count": len({row.player_id for row in rows}),
        "seasons": sorted({row.season for row in rows}),
        "club_count": len({row.club for row in rows}),
        "zero_minutes_count": sum(row.minutes == 0 for row in rows),
        "scope": "Only the supplied CSV rows; validation does not establish source eligibility.",
    }


def players(rows: list[PlayerSeason], *, name: str = "", club: str = "",
            position: str = "", season: str = "") -> dict:
    if season:
        season_start(season)
    matches = [row for row in rows
               if (not name or name.casefold() in row.player_name.casefold())
               and (not club or club.casefold() == row.club.casefold())
               and (not position or position == row.position)
               and (not season or season == row.season)]
    return {
        "schema_version": 1, "command": "players", "currency": "EUR",
        "filters": {"name": name, "club": club, "position": position, "season": season},
        "match_count": len(matches),
        "players": [player_record(row) for row in sorted(matches, key=lambda row: (row.season, row.player_id))],
    }
