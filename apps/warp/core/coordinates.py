"""Pass 0 deterministic coordinate parsing into WARP StudyCoordinates (WGS 84).

Papers print coordinates in many conventions (DMS, DDM, decimal degrees with
N/S/E/W, signed decimal pairs, bounding boxes). An LLM copies the printed
string verbatim; this module converts it into WGS 84 decimal degrees and
reports a warning rather than guessing whenever the string is ambiguous or
out of range.
"""

from __future__ import annotations

import re
from typing import Any

# Degree, minute, second markers (ASCII and Unicode variants).
_DEG = r"[°ºd]"
_MIN = r"[′'’m]"
_SEC = r"(?:″|''|\"|”|s)"

# DMS / DDM / decimal with explicit hemisphere letter (N/S or E/W), either
# trailing ("43°15'51\"N") or leading ("N 43°15.85'").
_PART = re.compile(
    rf"(?P<pre>[NSEW])?\s*"
    rf"(?P<deg>\d{{1,3}}(?:\.\d+)?)\s*{_DEG}?"
    rf"(?:\s*(?P<min>\d{{1,2}}(?:\.\d+)?)\s*{_MIN}?"
    rf"(?:\s*(?P<sec>\d{{1,2}}(?:\.\d+)?)\s*{_SEC}?)?)?"
    rf"\s*(?P<post>[NSEW])?",
    re.I,
)

# Signed decimal pair without N/S/E/W, e.g. "43.2642, -79.9192".
_SIGNED_PAIR = re.compile(
    r"(?P<lat>[+-]?\d{1,2}\.\d+)\s*[,;/\s]\s*(?P<lon>[+-]?\d{1,3}\.\d+)"
)

# Elevation in metres, e.g. "1250 m", "1,250 m a.s.l.", "elevation 420 m".
_ELEV = re.compile(
    r"(?:elev(?:ation)?\.?\s*[:=]?\s*)?(\d{1,4}(?:,\d{3})?(?:\.\d+)?)\s*m(?:\s*a\.?s\.?l\.?)?\b",
    re.I,
)


def _to_decimal(deg: float, minutes: float = 0.0, seconds: float = 0.0) -> float:
    return round(deg + minutes / 60.0 + seconds / 3600.0, 6)


def _parse_hemisphere_tokens(text: str) -> list[tuple[str, float]]:
    """Extract all (axis 'lat'|'lon', signed decimal value) tokens with N/S/E/W."""
    out: list[tuple[str, float]] = []
    # Match explicit hemisphere-tagged coordinates only (at least one of pre/post).
    pattern = re.compile(
        rf"(?P<pre>[NSEW])?\s*"
        rf"(?P<deg>\d{{1,3}}(?:\.\d+)?)\s*(?:{_DEG}|\s+)"
        rf"(?:\s*(?P<min>\d{{1,2}}(?:\.\d+)?)\s*{_MIN}?"
        rf"(?:\s*(?P<sec>\d{{1,2}}(?:\.\d+)?)\s*{_SEC}?)?)?"
        rf"\s*(?P<post>[NSEW])?",
        re.I,
    )
    # Also handle compact decimal with hemisphere like "43.26N" or "79.92W".
    compact = re.compile(
        rf"(?P<pre>[NSEW])?\s*"
        rf"(?P<deg>\d{{1,3}}(?:\.\d+)?)\s*{_DEG}?"
        rf"(?:\s*(?P<min>\d{{1,2}}(?:\.\d+)?)\s*{_MIN}"
        rf"(?:\s*(?P<sec>\d{{1,2}}(?:\.\d+)?)\s*{_SEC}?)?)?"
        rf"\s*(?P<post>[NSEW])",
        re.I,
    )
    matches = list(compact.finditer(text))
    if not matches:
        matches = [
            m for m in pattern.finditer(text) if (m.group("pre") or m.group("post"))
        ]
    for m in matches:
        hemi = (m.group("post") or m.group("pre") or "").upper()
        if hemi not in ("N", "S", "E", "W"):
            continue
        deg = float(m.group("deg"))
        mins = float(m.group("min")) if m.group("min") else 0.0
        secs = float(m.group("sec")) if m.group("sec") else 0.0
        if mins >= 60.0 or secs >= 60.0:
            continue
        val = _to_decimal(deg, mins, secs)
        if hemi in ("S", "W"):
            val = -val
        axis = "lat" if hemi in ("N", "S") else "lon"
        if axis == "lat" and not (-90.0 <= val <= 90.0):
            continue
        if axis == "lon" and not (-180.0 <= val <= 180.0):
            continue
        out.append((axis, val))
    return out


def parse_coordinates(raw: str | None) -> dict[str, Any]:
    """Parse printed coordinates into `{coordinates: [StudyCoordinates], warnings: [str]}`.

    Handles:
    - Single point (DMS, DDM, decimal with N/S/E/W, or signed decimal pair)
    - Multiple points separated by `;` or `|`
    - Bounding box (two latitudes and two longitudes in one expression)
    - Optional elevation in metres
    """
    text = (raw or "").strip()
    if not text:
        return {"coordinates": [], "warnings": []}

    elev_match = _ELEV.search(text)
    elevation = float(elev_match.group(1).replace(",", "")) if elev_match else None

    chunks = [part.strip() for part in re.split(r"[;|]", text) if part.strip()]
    coords: list[dict[str, Any]] = []
    warnings: list[str] = []

    for chunk in chunks:
        tokens = _parse_hemisphere_tokens(chunk)
        lats = [v for axis, v in tokens if axis == "lat"]
        lons = [v for axis, v in tokens if axis == "lon"]

        if len(lats) == 2 and len(lons) == 2:
            south, north = sorted(lats)
            west, east = sorted(lons)
            entry: dict[str, Any] = {
                "latitude": round((south + north) / 2.0, 6),
                "longitude": round((west + east) / 2.0, 6),
                "bbox_north": north,
                "bbox_south": south,
                "bbox_east": east,
                "bbox_west": west,
            }
            if elevation is not None:
                entry["elevation_m"] = elevation
            coords.append(entry)
            continue

        if lats and lons and len(lats) == len(lons):
            for lat, lon in zip(lats, lons):
                entry = {"latitude": lat, "longitude": lon}
                if elevation is not None:
                    entry["elevation_m"] = elevation
                coords.append(entry)
            continue

        # Fallback: signed decimal pair without hemisphere letters.
        signed = _SIGNED_PAIR.search(chunk)
        if signed and not tokens:
            lat = float(signed.group("lat"))
            lon = float(signed.group("lon"))
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                entry = {"latitude": round(lat, 6), "longitude": round(lon, 6)}
                if elevation is not None:
                    entry["elevation_m"] = elevation
                coords.append(entry)
                continue

        warnings.append(f"Could not parse coordinates cleanly: {chunk!r}")

    return {"coordinates": coords, "warnings": warnings}
