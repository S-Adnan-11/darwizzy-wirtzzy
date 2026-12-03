"""Conservative optional transfer context, separate from valuation targets."""

from datetime import date
from decimal import Decimal, InvalidOperation
import re
from urllib.parse import parse_qsl, urlsplit

from .baseline import InputError, money


def provenance_text(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 2048 or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise InputError(f"{label} must be nonempty bounded text without control characters")
    # Provenance is displayed as text, never fetched. Keep credential-bearing
    # URLs out of the bundle even when embedded in an attribution label.
    for match in re.finditer(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s]+", value):
        try:
            address = urlsplit(match.group())
            if address.scheme != "https" or not address.hostname or address.username is not None or address.password is not None:
                raise InputError(f"{label} URLs must use HTTPS without embedded credentials")
            address.port
        except ValueError as error:
            raise InputError(f"{label} contains an invalid source URL") from error
        for key, _ in parse_qsl(address.query) + parse_qsl(address.fragment):
            normalized = key.casefold().replace("-", "_")
            if (normalized in {"key", "api_key", "apikey", "authorization"}
                    or any(word in normalized for word in ("token", "signature", "secret"))):
                raise InputError(f"{label} URLs must not contain credential query or fragment fields")
    return value


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise InputError("Transfer context dates must use YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise InputError("Transfer context contains an invalid date") from error


def qualify_fee(player: dict, transfers: list, snapshot_date: str) -> dict:
    """Select an evidenced first permanent outgoing move; never infer a price.

    Inputs are normalized, identity-checked records from a separately reviewed
    adapter. This function does not acquire data or establish supplier rights.
    """
    result = dict(player_id=player["player_id"], season=player["season"],
                  status="unavailable", reason="No qualified permanent transfer in this snapshot",
                  amount_eur=None, currency=None, transfer_date=None, elapsed_days=None,
                  origin=None, destination=None, basis=None, source=None)
    cutoff = _date(player["feature_cutoff_date"])
    snapshot = _date(snapshot_date)
    if snapshot < cutoff:
        raise InputError("Transfer snapshot date precedes the feature cutoff")
    if not isinstance(transfers, list) or len(transfers) > 1000:
        raise InputError("Transfer context must contain at most 1000 records per player-season")
    candidates = []
    for record in transfers:
        if not isinstance(record, dict):
            raise InputError("Transfer context records must be objects")
        if record.get("player_id") != player["player_id"]:
            continue
        if record.get("origin") != player["club"] or record.get("type") != "permanent":
            continue
        try:
            moved = _date(record.get("date"))
        except InputError:
            return {**result, "reason": "A matching permanent transfer has an unverified date"}
        if cutoff < moved <= snapshot:
            candidates.append((moved, record))
    if not candidates:
        return result
    first = min(moved for moved, record in candidates)
    records = [record for moved, record in candidates if moved == first]
    # Exact repeated evidence is harmless; conflicting earliest records are not.
    if any(record != records[0] for record in records[1:]):
        return {**result, "reason": "Conflicting records for the first permanent outgoing transfer"}
    record = records[0]
    if record.get("identity_verified") is not True or record.get("record_verified") is not True:
        return {**result, "reason": "Transfer identity or chronology is unverified"}
    for field in ("origin", "destination", "source"):
        value = record.get(field)
        if not isinstance(value, str) or not value.strip() or len(value) > 2048 or any(ord(c) < 32 for c in value):
            return {**result, "reason": f"Transfer {field} is missing or unverified"}
    provenance_text(record["source"], "Transfer source")
    common = dict(transfer_date=first.isoformat(), elapsed_days=(first-cutoff).days,
                  origin=record["origin"], destination=record["destination"], source=record["source"])
    state = record.get("fee_status")
    if state == "undisclosed":
        return {**result, **common, "status": "undisclosed", "reason": "Reported fee is undisclosed"}
    if state == "missing":
        return {**result, **common, "reason": "Transfer is verified; reported fee is missing"}
    if record.get("currency") != "EUR":
        return {**result, **common, "reason": "Fee currency is not verified EUR; no conversion applied"}
    raw = record.get("amount_eur")
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,13}(?:\.[0-9]{1,2})?", raw):
        return {**result, **common, "reason": "Fee amount or units are unverified"}
    try:
        amount = Decimal(raw)
    except InvalidOperation:
        return {**result, **common, "reason": "Fee amount or units are unverified"}
    if not amount.is_finite() or amount > Decimal("1000000000000"):
        return {**result, **common, "reason": "Fee amount is outside the supported EUR range"}
    if state == "free":
        if amount != 0:
            return {**result, **common, "reason": "Free-transfer evidence conflicts with the amount"}
        return {**result, **common, "status": "free", "reason": "Verified free permanent transfer",
                "amount_eur": "0.00", "currency": "EUR", "basis": "guaranteed"}
    if state != "known" or amount <= 0:
        return {**result, **common, "reason": "A missing or zero fee is not evidence of a free transfer"}
    if record.get("basis") not in ("guaranteed", "total_including_addons"):
        return {**result, **common, "reason": "Reported fee basis is ambiguous"}
    return {**result, **common, "status": "known", "reason": "Qualified reported permanent-transfer context",
            "amount_eur": money(amount), "currency": "EUR", "basis": record["basis"]}
