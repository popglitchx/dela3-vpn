"""Approximate place lookup for the "Your place" map marker.

The app asks the user once for permission to look up their approximate
location from their internet address. Only the city, country and approximate
coordinates are kept and shown; the IP address is never stored or displayed.
"""
from __future__ import annotations

import json
import urllib.request

USER_AGENT = "Dela3VPN/1.0"

# Shown only until a real place is known; never a literal "Your place" pill.
DEFAULT_LABEL = ""
# Used only when the user declines the lookup or no lookup succeeds.
DEFAULT_LAT = 35.6892
DEFAULT_LON = 51.3890


def _get_json(url: str, timeout: float = 7.0):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(200_000)
    return json.loads(raw.decode("utf-8", "replace"))


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number < -90 or number > 90:
        return None
    return number


def _make_place(lat, lon, city, country, country_code=""):
    lat = _number(lat)
    lon = _number(lon)
    if lat is None or lon is None:
        return None
    if lon < -180 or lon > 180:
        return None
    city = str(city or "").strip()
    country = str(country or "").strip()
    label = ", ".join(part for part in (city, country) if part)
    return {
        "lat": lat,
        "lon": lon,
        "city": city,
        "country": country,
        "country_code": str(country_code or "").strip().upper(),
        "label": label,
    }


def _from_ipwho(data):
    if not isinstance(data, dict) or not data.get("success", False):
        return None
    return _make_place(data.get("latitude"), data.get("longitude"),
                       data.get("city"), data.get("country"), data.get("country_code"))


def _from_geojs(data):
    if not isinstance(data, dict):
        return None
    return _make_place(data.get("latitude"), data.get("longitude"),
                       data.get("city"), data.get("country"), data.get("country_code"))


def _from_ipapi(data):
    if not isinstance(data, dict) or data.get("error"):
        return None
    return _make_place(data.get("latitude"), data.get("longitude"),
                       data.get("city"), data.get("country_name"), data.get("country_code"))


PROVIDERS = [
    ("https://ipwho.is/", _from_ipwho),
    ("https://get.geojs.io/v1/ip/geo.json", _from_geojs),
    ("https://ipapi.co/json/", _from_ipapi),
]


def fetch_place():
    """Return a place dict from a public IP geolocation service, or None."""
    for url, parse in PROVIDERS:
        try:
            data = _get_json(url)
        except Exception:
            continue
        place = parse(data)
        if place:
            return place
    return None


def place_or_default(place):
    if isinstance(place, dict):
        lat = _number(place.get("lat"))
        lon = _number(place.get("lon"))
        if lat is not None and lon is not None and -180 <= lon <= 180:
            label = str(place.get("label") or "").strip()
            if not label:
                label = ", ".join(x for x in (str(place.get("city") or "").strip(),
                                              str(place.get("country") or "").strip()) if x)
            return {
                "lat": lat,
                "lon": lon,
                "city": str(place.get("city") or ""),
                "country": str(place.get("country") or ""),
                "country_code": str(place.get("country_code") or ""),
                "label": label,
            }
    return {"lat": DEFAULT_LAT, "lon": DEFAULT_LON, "city": "", "country": "",
            "country_code": "", "label": DEFAULT_LABEL}
