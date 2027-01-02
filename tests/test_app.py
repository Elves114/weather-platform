"""Testes do backend Weather MZ (stdlib unittest, sem rede).

Executar a partir da raiz do projeto:
    .venv/bin/python -m unittest discover -s tests -v
"""

import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

# Definir antes do import para o load_dotenv não usar valores reais do .env
os.environ.setdefault("OPENWEATHER_API_KEY", "test-key")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("FLASK_DEBUG", "0")

import requests  # noqa: E402
import app as weather_app  # noqa: E402


class FakeResponse:
    def __init__(self, status_code=200, payload=None, content=b""):
        self.status_code = status_code
        self._payload = payload
        self.content = content

    def json(self):
        if self._payload is None:
            raise ValueError("sem JSON")
        return self._payload


WEATHER_JSON = {
    "name": "Maputo",
    "main": {"temp": 23.1, "feels_like": 23.9, "humidity": 94, "pressure": 1018},
    "wind": {"speed": 3.5},
    "visibility": 10000,
    "weather": [{"description": "Chuva fraca", "main": "Rain"}],
}

UV_JSON = {"value": 15.03, "date_iso": "2027-01-02T12:00:00Z"}


class WeatherApiTests(unittest.TestCase):
    def setUp(self):
        self.client = weather_app.app.test_client()
        weather_app._cache.clear()
        patcher = patch.object(weather_app, "OPENWEATHER_API_KEY", "test-key")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _route(self, routes):
        """Devolve um side_effect para _session.get que responde por URL."""
        def side_effect(url, params=None, timeout=None):
            for suffix, response in routes.items():
                if url.endswith(suffix):
                    return response
            raise AssertionError(f"URL inesperada no teste: {url}")
        return side_effect

    # ------------------------------------------------------------ contrato
    def test_invalid_city_returns_404_json(self):
        response = self.client.get("/api/weather/naoexiste")
        self.assertEqual(response.status_code, 404)
        self.assertTrue(response.is_json)
        body = response.get_json()
        self.assertFalse(body["success"])
        self.assertEqual(body["error"], "Cidade não suportada")

    def test_method_not_allowed_returns_json_and_allow(self):
        response = self.client.post("/api/weather/maputo")
        self.assertEqual(response.status_code, 405)
        self.assertTrue(response.is_json)
        self.assertFalse(response.get_json()["success"])
        self.assertIn("GET", response.headers.get("Allow", ""))

    def test_unknown_api_route_returns_json(self):
        response = self.client.get("/api/naoexiste")
        self.assertEqual(response.status_code, 404)
        self.assertTrue(response.is_json)

    def test_favicon_is_served(self):
        response = self.client.get("/favicon.ico")
        self.assertEqual(response.status_code, 200)
        self.assertIn("image/svg+xml", response.content_type)

    def test_security_headers_on_html(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(response.headers.get("X-Frame-Options"), "DENY")
        self.assertIn("frame-ancestors 'none'", response.headers.get("Content-Security-Policy", ""))

    # ------------------------------------------------------------ segredos
    def test_network_error_does_not_leak_api_key(self):
        secret = "SUPER_SECRET_KEY_123"
        with patch.object(weather_app, "OPENWEATHER_API_KEY", secret):
            with patch.object(
                weather_app._session,
                "get",
                side_effect=requests.ConnectionError(
                    f"Connection failed for https://api.openweathermap.org/data/2.5/weather?appid={secret}"
                ),
            ):
                response = self.client.get("/api/weather/maputo")
        self.assertEqual(response.status_code, 502)
        self.assertNotIn(secret, response.get_data(as_text=True))
        self.assertNotIn("appid", response.get_data(as_text=True))
        self.assertEqual(response.get_json()["error"], weather_app.UPSTREAM_ERROR_MESSAGE)

    def test_http_error_does_not_leak_api_key(self):
        secret = "SUPER_SECRET_KEY_456"
        with patch.object(weather_app, "OPENWEATHER_API_KEY", secret):
            with patch.object(
                weather_app._session, "get",
                return_value=FakeResponse(status_code=401, payload={"cod": 401}),
            ):
                for path in ("/api/weather/maputo", "/api/uv/maputo", "/api/forecast/maputo"):
                    response = self.client.get(path)
                    self.assertEqual(response.status_code, 502, path)
                    text = response.get_data(as_text=True)
                    self.assertNotIn(secret, text, path)
                    self.assertEqual(response.get_json()["error"], weather_app.UPSTREAM_ERROR_MESSAGE)

    # ------------------------------------------------------------ dados
    def test_weather_combines_current_and_uv(self):
        side_effect = self._route({
            "/data/2.5/weather": FakeResponse(200, WEATHER_JSON),
            "/data/2.5/uvi": FakeResponse(200, UV_JSON),
        })
        with patch.object(weather_app._session, "get", side_effect=side_effect):
            response = self.client.get("/api/weather/maputo")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["success"])
        self.assertEqual(body["source"], "openweathermap")
        self.assertEqual(body["data"]["temperature"], 23.1)
        self.assertEqual(body["data"]["uvi"], 15.03)

    def test_weather_survives_uv_failure(self):
        def side_effect(url, params=None, timeout=None):
            if url.endswith("/weather"):
                return FakeResponse(200, WEATHER_JSON)
            if url.endswith("/uvi"):
                return FakeResponse(503)
            raise AssertionError(url)
        with patch.object(weather_app._session, "get", side_effect=side_effect):
            response = self.client.get("/api/weather/maputo")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.get_json()["data"]["uvi"])

    def test_forecast_groups_by_maputo_local_date(self):
        # 22:30 UTC de 2/1 = 00:30 de 3/1 em Maputo (UTC+2)
        # 00:30 UTC de 3/1 = 02:30 de 3/1 em Maputo -> mesmo dia local
        t_late = datetime(2027, 1, 2, 22, 30, tzinfo=timezone.utc).timestamp()
        t_early = datetime(2027, 1, 3, 0, 30, tzinfo=timezone.utc).timestamp()
        forecast_json = {
            "list": [
                {
                    "dt": t_late,
                    "main": {"temp_max": 30.0, "temp_min": 22.0},
                    "rain": {"3h": 4.5},
                    "weather": [{"description": "Chuva", "main": "Rain"}],
                },
                {
                    "dt": t_early,
                    "main": {"temp_max": 26.0, "temp_min": 20.0},
                    "weather": [{"description": "Chuva", "main": "Rain"}],
                },
            ]
        }
        with patch.object(weather_app._session, "get",
                          return_value=FakeResponse(200, forecast_json)):
            response = self.client.get("/api/forecast/maputo")
        self.assertEqual(response.status_code, 200)
        days = response.get_json()["data"]["forecast"]
        self.assertEqual(len(days), 1)
        self.assertEqual(days[0]["max_temp"], 30.0)
        self.assertEqual(days[0]["min_temp"], 20.0)
        self.assertEqual(days[0]["rainfall_mm"], 4.5)

    def test_dashboard_returns_current_uv_and_forecast(self):
        today = datetime.now(weather_app.LOCAL_TZ).date()
        ts = datetime(today.year, today.month, today.day, 10, 0,
                      tzinfo=weather_app.LOCAL_TZ).timestamp()
        forecast_json = {
            "list": [{
                "dt": ts,
                "main": {"temp_max": 28.0, "temp_min": 21.0},
                "weather": [{"description": "Céu limpo", "main": "Clear"}],
            }]
        }
        side_effect = self._route({
            "/data/2.5/weather": FakeResponse(200, WEATHER_JSON),
            "/data/2.5/uvi": FakeResponse(200, UV_JSON),
            "/data/2.5/forecast": FakeResponse(200, forecast_json),
        })
        with patch.object(weather_app._session, "get", side_effect=side_effect):
            response = self.client.get("/api/dashboard?city=maputo")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()["data"]
        self.assertEqual(data["uvi"], 15.03)
        self.assertEqual(data["forecast"][0]["day"], "Hoje")

    # ------------------------------------------------------------ tiles
    def test_tile_proxy_validation(self):
        self.assertEqual(self.client.get("/api/tiles/nope/5/16/16.png").status_code, 400)
        self.assertEqual(self.client.get("/api/tiles/temp/99/0/0.png").status_code, 400)
        self.assertEqual(self.client.get("/api/tiles/temp/2/9/0.png").status_code, 400)
        self.assertEqual(self.client.get("/api/tiles/temp/abc/0/0.png").status_code, 400)

        with patch.object(weather_app, "OPENWEATHER_API_KEY", ""):
            self.assertEqual(self.client.get("/api/tiles/temp/2/1/1.png").status_code, 503)

    def test_tile_proxy_returns_png(self):
        png = b"\x89PNG\r\n\x1a\nfake"
        with patch.object(weather_app._session, "get",
                          return_value=FakeResponse(200, content=png)):
            response = self.client.get("/api/tiles/temp/5/16/16.png")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content_type, "image/png")
        self.assertEqual(response.data, png)

    def test_search_returns_matching_cities(self):
        response = self.client.get("/api/search?q=bei")
        self.assertEqual(response.status_code, 200)
        names = [c["name"] for c in response.get_json()["data"]]
        self.assertEqual(names, ["Beira"])


if __name__ == "__main__":
    unittest.main()
