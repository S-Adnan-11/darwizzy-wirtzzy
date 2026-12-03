"""Build a static, offline valuation desk from an integrity-checked saved run."""

from collections import Counter
from datetime import date
from hashlib import sha256
from importlib import resources
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import struct
import tempfile
import zlib
from urllib.parse import parse_qsl, urlsplit

from .baseline import InputError

MAX_CONTEXT_BYTES = 16 * 1024 * 1024
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_IMAGE_SIDE = 2048
MAX_IMAGE_PIXELS = 4_000_000
DISPOSITIONS = {"pending_acquisition", "source_unavailable", "excluded", "eligible"}
PHOTO_FIELDS = {"player_id", "path", "sha256", "source", "permission", "identity_verified", "kind"}


def _pairs(items):
    value = {}
    for key, item in items:
        if key in value:
            raise InputError(f"Duplicate context JSON key: {key}")
        value[key] = item
    return value


def _text(value, label, maximum=2048):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise InputError(f"{label} must be a nonempty string of at most {maximum} characters")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise InputError(f"{label} must not contain control characters")
    return value


def _provenance_text(value, label):
    value = _text(value, label)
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


def _iso_date(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise InputError(f"{label} must use YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as error:
        raise InputError(f"{label} is not a valid calendar date") from error
    return value


def _list(value, label):
    if not isinstance(value, list) or len(value) > 100_000:
        raise InputError(f"{label} must be a bounded JSON array")
    return value


def _safe_relative(root, relative):
    _text(relative, "Photo path")
    name = PurePosixPath(relative)
    if (name.is_absolute() or re.match(r"^[A-Za-z]:", relative) or "\\" in relative
            or any(part in ("", ".", "..") for part in relative.split("/"))
            or ":" in relative or "\x00" in relative):
        raise InputError("Photo path must be a safe relative path inside the context directory")
    candidate = root.joinpath(*name.parts)
    for part in (candidate, *candidate.parents):
        if part == root:
            break
        if part.is_symlink():
            raise InputError("Photo paths must not follow symbolic links")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise InputError("Photo path escapes the context directory or is not a file")
    return resolved


def _image_dimensions(data, suffix):
    """Check bounded raster structure before the browser decodes local image bytes."""
    if len(data) > MAX_IMAGE_BYTES:
        raise InputError("Photo exceeds the 4 MiB limit")
    if suffix.lower() == ".png" and data.startswith(b"\x89PNG\r\n\x1a\n"):
        offset, dimensions, compressed, ended = 8, None, bytearray(), False
        while offset + 12 <= len(data):
            length = int.from_bytes(data[offset:offset + 4], "big")
            kind = data[offset + 4:offset + 8]
            end = offset + 12 + length
            if end > len(data):
                raise InputError("Photo PNG is truncated")
            body = data[offset + 8:offset + 8 + length]
            checksum = int.from_bytes(data[offset + 8 + length:end], "big")
            if zlib.crc32(kind + body) & 0xFFFFFFFF != checksum:
                raise InputError("Photo PNG checksum mismatch")
            if dimensions is None:
                if kind != b"IHDR" or length != 13:
                    raise InputError("Photo PNG must begin with a valid IHDR")
                width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", body)
                _bound_dimensions(width, height)
                channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
                valid_depths = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8}, 4: {8, 16}, 6: {8, 16}}
                if depth not in valid_depths.get(color, set()) or compression or filtering or interlace:
                    raise InputError("Photo PNG must use supported non-interlaced raster encoding")
                dimensions = (width, height)
                row_bytes = (width * channels * depth + 7) // 8 + 1
                expected_bytes = row_bytes * height
            elif kind == b"IHDR":
                raise InputError("Photo PNG contains a duplicate IHDR")
            if kind == b"IDAT":
                compressed.extend(body)
            if kind == b"IEND":
                if length or end != len(data):
                    raise InputError("Photo PNG contains trailing or invalid content")
                ended = True
                break
            offset = end
        if dimensions is None or not ended or not compressed:
            raise InputError("Photo PNG is incomplete")
        try:
            decoder = zlib.decompressobj()
            decoded = decoder.decompress(compressed, expected_bytes + 1)
            if (len(decoded) != expected_bytes or decoder.unconsumed_tail or not decoder.eof
                    or decoder.unused_data or any(decoded[i] > 4 for i in range(0, len(decoded), row_bytes))):
                raise InputError("Photo PNG has invalid or oversized pixel data")
        except zlib.error as error:
            raise InputError("Photo PNG has invalid compressed pixels") from error
        return "image/png", *dimensions
    if suffix.lower() in {".jpg", ".jpeg"} and data.startswith(b"\xff\xd8"):
        offset, dimensions, saw_scan = 2, None, False
        while offset < len(data):
            if data[offset] != 0xFF:
                raise InputError("Photo JPEG marker is invalid")
            while offset < len(data) and data[offset] == 0xFF:
                offset += 1
            if offset >= len(data):
                break
            marker = data[offset]
            offset += 1
            if marker == 0xD9:
                if offset != len(data) or dimensions is None or not saw_scan:
                    raise InputError("Photo JPEG contains trailing or incomplete content")
                return "image/jpeg", *dimensions
            if marker in {0xD8, 0x00} or 0xD0 <= marker <= 0xD7:
                raise InputError("Photo JPEG marker sequence is invalid")
            if offset + 2 > len(data):
                break
            length = int.from_bytes(data[offset:offset + 2], "big")
            if length < 2 or offset + length > len(data):
                raise InputError("Photo JPEG is truncated")
            body = data[offset + 2:offset + length]
            if marker in {0xC0, 0xC2}:
                if len(body) < 6 or body[0] != 8 or body[5] not in {1, 3, 4}:
                    raise InputError("Photo JPEG frame is unsupported")
                height, width = struct.unpack(">HH", body[1:5])
                _bound_dimensions(width, height)
                if dimensions is not None and dimensions != (width, height):
                    raise InputError("Photo JPEG frame dimensions conflict")
                dimensions = (width, height)
            elif marker in {0xC1, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
                raise InputError("Photo JPEG uses an unsupported frame")
            offset += length
            if marker == 0xDA:
                saw_scan = True
                while offset < len(data):
                    if data[offset] != 0xFF:
                        offset += 1
                        continue
                    following = offset + 1
                    while following < len(data) and data[following] == 0xFF:
                        following += 1
                    if following >= len(data):
                        break
                    if data[following] == 0 or 0xD0 <= data[following] <= 0xD7:
                        offset = following + 1
                        continue
                    break
        raise InputError("Photo JPEG is incomplete")
    raise InputError("Photo must be PNG or JPEG with matching content and extension; SVG/HTML are not accepted")


def _bound_dimensions(width, height):
    if (not 0 < width <= MAX_IMAGE_SIDE or not 0 < height <= MAX_IMAGE_SIDE
            or width * height > MAX_IMAGE_PIXELS):
        raise InputError("Photo dimensions exceed the supported 2048px / 4 megapixel bounds")


def _load_context(path, players):
    """Validate optional own-product metadata without changing run calculations."""
    empty = {"photos": {}, "fees": {}, "coverage": None, "snapshot_date": None}
    if path is None:
        return empty, {}
    from .context import qualify_fee
    location = Path(path).resolve(strict=True)
    if location.stat().st_size > MAX_CONTEXT_BYTES:
        raise InputError("Report context exceeds the 16 MiB limit")
    try:
        value = json.loads(location.read_text(encoding="utf-8-sig"), object_pairs_hook=_pairs,
                           parse_constant=lambda value: (_ for _ in ()).throw(InputError("Context JSON must be finite")))
    except InputError:
        raise
    except (ValueError, RecursionError) as error:
        raise InputError("Report context must be valid JSON") from error
    if not isinstance(value, dict) or type(value.get("schema_version")) is not int or value.get("schema_version") != 1:
        raise InputError("Report context requires schema_version 1")
    if set(value) - {"schema_version", "photos", "fees", "coverage", "snapshot_date"}:
        raise InputError("Report context contains unknown top-level fields")
    result, assets = empty, {}
    if "snapshot_date" in value:
        _iso_date(value["snapshot_date"], "Context snapshot date")
    identities = {row["player_id"] for row in players}
    rows_by_key = {(row["player_id"], row["season"]): row for row in players}
    coverage = value.get("coverage")
    if coverage is not None:
        if not isinstance(coverage, dict) or set(coverage) - {"snapshot_date", "candidates", "basis"}:
            raise InputError("Coverage context must contain a candidate inventory and snapshot date")
        candidates, seen = [], set()
        for item in _list(coverage.get("candidates"), "Coverage candidates"):
            if not isinstance(item, dict) or set(item) - {"player_id", "season", "player_name", "club", "position", "status", "reason"}:
                raise InputError("Coverage candidates contain unsupported fields")
            candidate = {field: _text(item.get(field), f"Candidate {field}", 512)
                         for field in ("player_id", "season", "player_name", "club", "position", "status", "reason")}
            from .baseline import season_start
            season_start(candidate["season"])
            key = (candidate["player_id"], candidate["season"])
            if key in seen or candidate["status"] not in DISPOSITIONS:
                raise InputError("Coverage candidates require unique player-season keys and explicit dispositions")
            if key in rows_by_key and candidate["status"] != "eligible":
                raise InputError("A saved scored-input row cannot be pending, unavailable or excluded in coverage context")
            if key in rows_by_key and any(candidate[field] != rows_by_key[key][field] for field in ("player_name", "club", "position")):
                raise InputError("Coverage identity or historical club conflicts with its saved-run key")
            seen.add(key)
            identities.add(candidate["player_id"])
            candidates.append(candidate)
        if not set(rows_by_key) <= seen:
            raise InputError("Coverage inventory must include every displayed saved-run player-season")
        result["coverage"] = {"snapshot_date": _iso_date(coverage.get("snapshot_date"), "Coverage snapshot date"),
                              "basis": _text(coverage.get("basis", "supplied_candidate_inventory"), "Coverage basis", 512),
                              "candidates": candidates,
                              "counts": dict(sorted(Counter(row["status"] for row in candidates).items()))}
    seen_photos = set()
    for item in _list(value.get("photos", []), "Photos"):
        if not isinstance(item, dict) or set(item) != PHOTO_FIELDS:
            raise InputError("Each photo needs player_id, path, sha256, source, permission, identity_verified and kind")
        identity = _text(item["player_id"], "Photo player_id", 512)
        if identity in seen_photos or identity not in identities:
            raise InputError("Photo identities must be unique and belong to the displayed inventory")
        seen_photos.add(identity)
        if item["identity_verified"] is not True or item["kind"] not in {"authentic", "fictional"}:
            raise InputError("Photos require verified identity and authentic or explicitly fictional kind")
        source = _provenance_text(item["source"], "Photo source")
        permission = _provenance_text(item["permission"], "Photo permission")
        if not re.fullmatch(r"[a-f0-9]{64}", str(item["sha256"])):
            raise InputError("Photo sha256 must be a lowercase SHA-256 digest")
        asset = _safe_relative(location.parent, item["path"])
        if asset.stat().st_size > MAX_IMAGE_BYTES:
            raise InputError("Photo exceeds the 4 MiB limit")
        data = asset.read_bytes()
        digest = sha256(data).hexdigest()
        if digest != item["sha256"]:
            raise InputError("Photo digest mismatch; restore the verified local asset")
        mime, width, height = _image_dimensions(data, asset.suffix)
        filename = "photo-" + digest + (".png" if mime == "image/png" else ".jpg")
        assets[filename] = data
        result["photos"][identity] = {"path": "assets/" + filename, "width": width, "height": height,
                                       "source": source, "permission": permission, "kind": item["kind"]}
    fee_keys = set()
    for item in _list(value.get("fees", []), "Fees"):
        if not isinstance(item, dict) or set(item) != {"player_id", "season", "transfers"}:
            raise InputError("Fee context requires player_id, season and transfers")
        key = (_text(item["player_id"], "Fee player_id", 512), _text(item["season"], "Fee season", 7))
        if key in fee_keys or key not in rows_by_key:
            raise InputError("Fee keys must be unique and present in the saved run")
        fee_keys.add(key)
        qualified = qualify_fee(rows_by_key[key], _list(item["transfers"], "Transfers"), value.get("snapshot_date"))
        result["fees"]["\x1f".join(key)] = qualified
    result["snapshot_date"] = value.get("snapshot_date")
    return result, assets


def _browser_value(value):
    """Preserve integer digits that JavaScript cannot represent exactly.

    This is a presentation adapter only. Saved inputs, predictions, metrics and
    their result digest remain unchanged; the display has its own digest.
    """
    if type(value) is int and abs(value) > 9_007_199_254_740_991:
        return str(value)
    if isinstance(value, dict):
        return {key: _browser_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_browser_value(item) for item in value]
    return value


def _safe_json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def generate_report(run_path, output_path, context_path=None):
    """Verify a saved run and atomically create a new local browser bundle.

    This function reads results only. It never fits an estimator or follows URLs.
    Context is an optional, local schema-version-1 JSON file; photo paths are
    relative to that file and verified before copying into the new bundle.
    """
    from .runs import load_run
    run = load_run(run_path)
    result = run["result"]
    context, photos = _load_context(context_path, result["players"])
    destination = Path(output_path).absolute()
    if destination.exists() or destination.is_symlink():
        raise InputError("Report output already exists; choose a new directory")
    parent = destination.parent.resolve(strict=True)
    if not parent.is_dir() or destination.parent.is_symlink():
        raise InputError("Report output parent must be an existing directory")
    payload = _safe_json(_browser_value({"schema_version": 1, "manifest": run["manifest"], "result": result, "context": context}))
    payload_digest = sha256(payload.encode("utf-8")).hexdigest()
    static = resources.files("darwizzy_wirtzzy").joinpath("static")
    html = static.joinpath("workspace.html").read_text(encoding="utf-8")
    html = html.replace("__REPORT_JSON__", payload).replace("__REPORT_SHA256__", payload_digest)
    staging = Path(tempfile.mkdtemp(prefix=".valuation-report-", dir=parent))
    try:
        (staging / "assets").mkdir()
        for name in ("workspace.css", "workspace.js", "BarlowCondensed-Bold.ttf", "OFL.txt"):
            asset = static.joinpath(name)
            (staging / "assets" / name).write_bytes(asset.read_bytes())
        for name, data in photos.items():
            (staging / "assets" / name).write_bytes(data)
        (staging / "index.html").write_text(html, encoding="utf-8", newline="\n")
        (staging / "bundle.json").write_text(_safe_json({"schema_version": 1, "result_sha256": run["manifest"]["result_sha256"],
                                                        "display_sha256": payload_digest, "photo_count": len(context["photos"])}), encoding="utf-8")
        lock = parent / (".valuation-report-lock-" + sha256(destination.name.encode()).hexdigest())
        try:
            lock.mkdir()
        except FileExistsError as error:
            raise InputError("Report output is locked; choose a new directory") from error
        try:
            if destination.exists() or destination.is_symlink():
                raise InputError("Report output already exists; choose a new directory")
            os.rename(staging, destination)
        finally:
            lock.rmdir()
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return {"schema_version": 1, "command": "report", "currency": "EUR", "status": "created", "entrypoint": "index.html",
            "result_sha256": run["manifest"]["result_sha256"], "photo_count": len(context["photos"]),
            "displayed_identity_count": len({row["player_id"] for row in result["players"]}
                                            | {row["player_id"] for row in (context["coverage"] or {}).get("candidates", [])})}
