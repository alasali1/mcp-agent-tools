import json

import httpx
import pytest

from src.server.tools import weather_tool


def _mock_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host.startswith("geocoding"):
            if request.url.params["name"] == "Nowhereville":
                return httpx.Response(200, json={})
            return httpx.Response(200, json={"results": [
                {"name": "Portland", "admin1": "Maine", "country": "United States", "country_code": "US",
                 "latitude": 43.66, "longitude": -70.26},
                {"name": "Portland", "admin1": "Oregon", "country": "United States", "country_code": "US",
                 "latitude": 45.52, "longitude": -122.68},
            ]})
        assert request.url.params["latitude"] == "45.52"
        return httpx.Response(200, json={
            "timezone": "America/Los_Angeles",
            "current": {"time": "2026-11-17T10:00", "temperature_2m": 10.0, "apparent_temperature": 8.0,
                        "relative_humidity_2m": 80, "precipitation": 1.2, "weather_code": 61,
                        "wind_speed_10m": 15.0, "wind_direction_10m": 200, "wind_gusts_10m": 30.0},
            "current_units": {"temperature_2m": "C", "apparent_temperature": "C", "relative_humidity_2m": "%",
                              "precipitation": "mm", "wind_speed_10m": "km/h", "wind_gusts_10m": "km/h"},
        })

    return httpx.MockTransport(handler)


async def test_structured_report_and_state_disambiguation() -> None:
    async with httpx.AsyncClient(transport=_mock_transport()) as client:
        out = json.loads(await weather_tool.get_current_weather("Portland, OR", client=client))
    assert out["location"] == "Portland, Oregon, United States"
    assert out["temperature"] == {"celsius": 10.0, "fahrenheit": 50.0}
    assert out["conditions"] == "Slight rain"
    assert out["precipitation"] == {"value": 1.2, "unit": "mm"}
    assert out["wind_speed"] == {"value": 15.0, "unit": "km/h"}


async def test_unknown_city_returns_error() -> None:
    async with httpx.AsyncClient(transport=_mock_transport()) as client:
        out = await weather_tool.get_current_weather("Nowhereville", client=client)
    assert out.startswith("ERROR [get_current_weather] LocationNotFound")


async def test_http_error_returns_error() -> None:
    transport = httpx.MockTransport(lambda r: httpx.Response(503))
    async with httpx.AsyncClient(transport=transport) as client:
        out = await weather_tool.get_current_weather("Seattle", client=client)
    assert "UpstreamHTTPError" in out and "503" in out


@pytest.mark.network
async def test_live_api() -> None:
    out = await weather_tool.get_current_weather("Seattle, WA")
    data = json.loads(out)
    assert "Seattle" in data["location"] and data["temperature"]["celsius"] is not None
