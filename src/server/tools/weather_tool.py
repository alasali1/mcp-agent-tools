"""Live weather lookup using the free Open-Meteo geocoding and forecast APIs.

No API key is required. Both requests are made asynchronously with
:class:`httpx.AsyncClient`.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from .errors import format_error

TOOL_NAME = "get_current_weather"

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
HTTP_TIMEOUT = httpx.Timeout(10.0, connect=5.0)

CURRENT_FIELDS = (
    "temperature_2m",
    "apparent_temperature",
    "relative_humidity_2m",
    "precipitation",
    "weather_code",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
)

# WMO weather interpretation codes, as documented by Open-Meteo.
WMO_CODES: dict[int, str] = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Depositing rime fog",
    51: "Light drizzle", 53: "Moderate drizzle", 55: "Dense drizzle",
    56: "Light freezing drizzle", 57: "Dense freezing drizzle",
    61: "Slight rain", 63: "Moderate rain", 65: "Heavy rain",
    66: "Light freezing rain", 67: "Heavy freezing rain",
    71: "Slight snowfall", 73: "Moderate snowfall", 75: "Heavy snowfall", 77: "Snow grains",
    80: "Slight rain showers", 81: "Moderate rain showers", 82: "Violent rain showers",
    85: "Slight snow showers", 86: "Heavy snow showers",
    95: "Thunderstorm", 96: "Thunderstorm with slight hail", 99: "Thunderstorm with heavy hail",
}

US_STATES: dict[str, str] = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
    "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee",
    "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}


class WeatherLookupError(RuntimeError):
    """Raised for user-facing weather lookup failures (e.g. unknown city)."""


def _split_city(city: str) -> tuple[str, list[str]]:
    """Split ``"Portland, OR"`` into ``("Portland", ["oregon"])``.

    Open-Meteo's geocoder only matches bare place names, so any qualifiers
    (state, country) are used afterwards to pick among candidate matches.
    """
    name, *qualifiers = [part.strip() for part in city.split(",")]
    expanded = [US_STATES.get(q.upper(), q).lower() for q in qualifiers if q]
    return name, expanded


def _pick_location(results: list[dict[str, Any]], qualifiers: list[str]) -> dict[str, Any]:
    """Choose the best geocoding match, preferring ones matching the qualifiers."""
    if not qualifiers:
        return results[0]
    for candidate in results:
        haystack = {
            str(candidate.get(key, "")).lower()
            for key in ("admin1", "admin2", "country", "country_code")
        }
        if all(any(q == h or q in h for h in haystack if h) for q in qualifiers):
            return candidate
    return results[0]


async def geocode(client: httpx.AsyncClient, city: str) -> dict[str, Any]:
    """Resolve a city name to coordinates using Open-Meteo geocoding."""
    name, qualifiers = _split_city(city)
    if not name:
        raise WeatherLookupError("City name is empty.")
    resp = await client.get(
        GEOCODING_URL, params={"name": name, "count": 10, "language": "en", "format": "json"}
    )
    resp.raise_for_status()
    results = resp.json().get("results") or []
    if not results:
        raise WeatherLookupError(f"No location found matching '{city}'.")
    return _pick_location(results, qualifiers)


async def fetch_current(client: httpx.AsyncClient, latitude: float, longitude: float) -> dict[str, Any]:
    """Fetch current conditions for a coordinate pair."""
    resp = await client.get(
        FORECAST_URL,
        params={
            "latitude": latitude,
            "longitude": longitude,
            "current": ",".join(CURRENT_FIELDS),
            "temperature_unit": "celsius",
            "wind_speed_unit": "kmh",
            "precipitation_unit": "mm",
            "timezone": "auto",
        },
    )
    resp.raise_for_status()
    return resp.json()


def build_report(location: dict[str, Any], forecast: dict[str, Any]) -> dict[str, Any]:
    """Shape raw API payloads into a compact, structured weather report."""
    current = forecast.get("current") or {}
    units = forecast.get("current_units") or {}
    code = current.get("weather_code")
    temp_c = current.get("temperature_2m")

    def with_unit(key: str) -> dict[str, Any]:
        return {"value": current.get(key), "unit": units.get(key)}

    place = ", ".join(
        str(p) for p in (location.get("name"), location.get("admin1"), location.get("country")) if p
    )
    return {
        "location": place,
        "latitude": location.get("latitude"),
        "longitude": location.get("longitude"),
        "observed_at_local": current.get("time"),
        "timezone": forecast.get("timezone"),
        "temperature": {
            "celsius": temp_c,
            "fahrenheit": round(temp_c * 9 / 5 + 32, 1) if isinstance(temp_c, (int, float)) else None,
        },
        "feels_like": with_unit("apparent_temperature"),
        "conditions": WMO_CODES.get(code, f"Unknown (WMO code {code})") if code is not None else None,
        "weather_code": code,
        "relative_humidity": with_unit("relative_humidity_2m"),
        "precipitation": with_unit("precipitation"),
        "wind_speed": with_unit("wind_speed_10m"),
        "wind_gusts": with_unit("wind_gusts_10m"),
        "wind_direction_degrees": current.get("wind_direction_10m"),
        "source": "Open-Meteo (open-meteo.com)",
    }


async def get_current_weather(city: str, client: httpx.AsyncClient | None = None) -> str:
    """Look up current weather for ``city`` and return a JSON report.

    Never raises; all failures are returned as formatted error strings.

    Args:
        city: City name, optionally qualified (``"Boise"``, ``"Portland, OR"``,
            ``"Paris, France"``).
        client: Optional shared HTTP client (mainly for testing).
    """
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=HTTP_TIMEOUT, headers={"User-Agent": "mcp-agent-tools/0.1"})
    try:
        location = await geocode(http, city)
        forecast = await fetch_current(http, location["latitude"], location["longitude"])
        return json.dumps(build_report(location, forecast), indent=2, ensure_ascii=False)
    except WeatherLookupError as exc:
        return format_error(TOOL_NAME, "LocationNotFound", str(exc),
                            "Try a simpler or more common spelling, e.g. 'Seattle' or 'Portland, OR'.")
    except httpx.TimeoutException:
        return format_error(TOOL_NAME, "Timeout", "The weather service did not respond in time.",
                            "Retry once; if it fails again, tell the user weather is unavailable.")
    except httpx.HTTPStatusError as exc:
        return format_error(TOOL_NAME, "UpstreamHTTPError",
                            f"Weather API returned HTTP {exc.response.status_code}.")
    except httpx.HTTPError as exc:
        return format_error(TOOL_NAME, "NetworkError", f"{type(exc).__name__}: {exc}")
    except Exception as exc:  # noqa: BLE001 - tool must never crash the server
        return format_error(TOOL_NAME, type(exc).__name__, str(exc))
    finally:
        if owns_client:
            await http.aclose()
