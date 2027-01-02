"""
backend/app.py — Backend do Weather MZ (Flask).

Serve o dashboard, o mapa e a API JSON. Os dados vêm da OpenWeatherMap;
sem chave configurada a API responde em modo mock explícito (is_mock: true).
"""

import hashlib
import json
import logging
import os
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, request, send_from_directory
from flask_cors import CORS
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Carregar .env
load_dotenv(Path(__file__).parent.parent / ".env")

logger = logging.getLogger("weather_mz")

# Caminhos
BASE_DIR = Path(__file__).parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
CITIES_FILE = BASE_DIR / "cities.json"

# Constantes
LOCAL_TZ = ZoneInfo("Africa/Maputo")
OWM_BASE = "https://api.openweathermap.org/data/2.5"
OWM_TILE_BASE = "https://tile.openweathermap.org/map"
VALID_TILE_LAYERS = ("temp", "wind", "precipitation", "clouds", "pressure")
UPSTREAM_ERROR_MESSAGE = "Serviço meteorológico indisponível. Tente novamente em breve."
UNEXPECTED_RESPONSE_MESSAGE = "Resposta inesperada do serviço meteorológico."

# Configuração
OPENWEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY", "").strip()
FLASK_ENV = os.getenv("FLASK_ENV", "development")
FLASK_DEBUG = os.getenv("FLASK_DEBUG", "0") == "1"
SECRET_KEY = os.getenv("SECRET_KEY", "").strip()
CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "http://localhost:5000").split(",")
    if origin.strip()
]

# SECRET_KEY não é usada em sessões, mas precisa de valor estável se houver cookies.
if not SECRET_KEY:
    SECRET_KEY = secrets.token_hex(32)
    logger.warning(
        "SECRET_KEY não definida; a usar chave efémera de processo. Defina SECRET_KEY no .env."
    )

if FLASK_DEBUG and FLASK_ENV == "production":
    raise RuntimeError("FLASK_DEBUG não pode estar ativo em produção")

# Carregar cidades
with open(CITIES_FILE, "r", encoding="utf-8") as f:
    CITIES_DATA = json.load(f)

CITIES = {c["key"]: c for c in CITIES_DATA["cities"]}


# ============================================================================
# Cliente HTTP para a OpenWeatherMap
# ============================================================================

class UpstreamError(Exception):
    """Falha ao contactar a OpenWeatherMap.

    A mensagem é apenas para diagnóstico interno; nunca deve ser enviada ao
    cliente, porque o URL da OWM inclui a chave da API.
    """


def _service_path(url: str) -> str:
    """Caminho do URL sem query string (nunca inclui o appid)."""
    return urlparse(url).path or "?"


def _build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": "WeatherMZ/1.0"})
    retry_defaults = dict(
        total=2,
        connect=2,
        read=2,
        status=2,
        backoff_factor=0.3,
        status_forcelist=(429, 500, 502, 503, 504),
        raise_on_status=False,
    )
    try:
        retry = Retry(allowed_methods=frozenset(["GET"]), **retry_defaults)
    except TypeError:  # urllib3 < 1.26 usa method_whitelist
        retry = Retry(method_whitelist=frozenset(["GET"]), **retry_defaults)
    # Pool alargado: o browser pede rajadas de ~30 tiles em simultâneo
    # (o padrão é 10, o que descarta e recria ligações sem parar).
    adapter = HTTPAdapter(max_retries=retry, pool_connections=32, pool_maxsize=32)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


_session = _build_session()


def _owm_get(url: str, params: dict | None = None, timeout: int = 10) -> requests.Response:
    """GET autenticado à OWM. Lança UpstreamError sem expor URL/chave."""
    query = dict(params or {})
    query["appid"] = OPENWEATHER_API_KEY
    try:
        resp = _session.get(url, params=query, timeout=timeout)
    except requests.RequestException as exc:
        logger.warning(
            "Falha de rede ao contactar a OWM %s (%s)",
            _service_path(url),
            type(exc).__name__,
        )
        raise UpstreamError("network") from None
    if resp.status_code >= 400:
        logger.warning("OWM respondeu HTTP %s em %s", resp.status_code, _service_path(url))
        raise UpstreamError(f"http_{resp.status_code}")
    return resp


def _owm_json(url: str, params: dict | None = None) -> dict:
    resp = _owm_get(url, params=params)
    try:
        return resp.json()
    except ValueError:
        logger.warning("OWM devolveu JSON inválido em %s", _service_path(url))
        raise UpstreamError("invalid_json") from None


# ============================================================================
# Cache em memória com limite de entradas
# ============================================================================

_cache: dict = {}
_CACHE_MAX_ENTRIES = 512
CACHE_TTL = {
    "weather": 300,      # 5 min
    "forecast": 600,     # 10 min
    "uv": 600,           # 10 min
    "cities": 300,       # 5 min
    "health": 60,        # 1 min
    "tile": 600,         # 10 min
}


def _cache_get(key: str):
    """Obter do cache se ainda for válido para o TTL com que foi guardado."""
    entry = _cache.get(key)
    if not entry:
        return None
    data, timestamp, ttl = entry
    if time.time() - timestamp >= ttl:
        _cache.pop(key, None)
        return None
    return data


def _cache_set(key: str, data, ttl_key: str) -> None:
    """Guardar no cache, libertando entradas expiradas/antigas se necessário."""
    if len(_cache) >= _CACHE_MAX_ENTRIES and key not in _cache:
        now = time.time()
        for expired in [k for k, (_, ts, ttl) in _cache.items() if now - ts >= ttl]:
            _cache.pop(expired, None)
        if len(_cache) >= _CACHE_MAX_ENTRIES:
            oldest = sorted(_cache, key=lambda k: _cache[k][1])
            for old_key in oldest[: max(1, _CACHE_MAX_ENTRIES // 4)]:
                _cache.pop(old_key, None)
    _cache[key] = (data, time.time(), CACHE_TTL[ttl_key])


def _mock_seed(city_key: str, data_type: str) -> int:
    """Seed determinístico para mock (md5 em vez de hash())."""
    hash_str = f"{city_key}:{data_type}:2024"
    return int(hashlib.md5(hash_str.encode()).hexdigest()[:8], 16)


def _api_response(success: bool, data=None, error: str = None, source: str = "api", status: int = 200):
    """Resposta JSON padronizada."""
    return jsonify({
        "success": success,
        "data": data,
        "error": error,
        "source": source,
    }), status


# Criar app
app = Flask(__name__)
app.config["SECRET_KEY"] = SECRET_KEY
CORS(app, origins=CORS_ORIGINS)


# ============================================================================
# API Endpoints
# ============================================================================

@app.route("/api/health", methods=["GET"])
def health_check():
    """Status da API. Distingue 'up' de 'up + API key'."""
    cache_key = "health"
    cached = _cache_get(cache_key)
    if cached:
        return _api_response(True, data=cached, source="health")

    has_key = bool(OPENWEATHER_API_KEY)
    data = {
        "status": "ok",
        "api_configured": has_key,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    _cache_set(cache_key, data, "health")
    return _api_response(True, data=data, source="health")


@app.route("/api/cities", methods=["GET"])
def list_cities():
    """Lista cidades de cities.json (fonte única)."""
    cache_key = "cities"
    cached = _cache_get(cache_key)
    if cached:
        return _api_response(True, data=cached, source="cities")

    cities_list = []
    for city_key, c in CITIES.items():
        cities_list.append({
            "key": city_key,
            "name": c["name"],
            "province": c["province"],
            "capital": c["capital"],
            "country": CITIES_DATA["country"],
            "lat": c["lat"],
            "lon": c["lon"],
            "population": c["population"],
        })
    data = {"cities": cities_list, "total": len(cities_list)}
    _cache_set(cache_key, data, "cities")
    return _api_response(True, data=data, source="cities")


def _uv_payload(city_key: str):
    """Índice UV atual (OpenWeatherMap /data/2.5/uvi). Devolve (data, source, error, status)."""
    if city_key not in CITIES:
        return None, "error", "Cidade não suportada", 404

    cache_key = f"uv:{city_key}"
    cached = _cache_get(cache_key)
    if cached:
        return cached, "cache", None, 200

    c = CITIES[city_key]

    # Mock determinístico (sem chave)
    if not OPENWEATHER_API_KEY:
        seed = _mock_seed(city_key, "uv")
        data = {
            "city": c["name"],
            "city_key": city_key,
            "uvi": round((seed % 120) / 10, 1),
            "is_mock": True,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        _cache_set(cache_key, data, "uv")
        return data, "mock", None, 200

    # Modo real
    try:
        owm = _owm_json(f"{OWM_BASE}/uvi", {"lat": c["lat"], "lon": c["lon"]})
        value = owm.get("value")
        if value is None:
            raise ValueError("Resposta UV sem valor")

        data = {
            "city": c["name"],
            "city_key": city_key,
            "uvi": round(float(value), 2),
            "date_iso": owm.get("date_iso"),
            "is_mock": False,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        _cache_set(cache_key, data, "uv")
        return data, "openweathermap", None, 200

    except UpstreamError:
        return None, "error", UPSTREAM_ERROR_MESSAGE, 502
    except (KeyError, TypeError, ValueError):
        logger.exception("Resposta UV inesperada da OWM para %s", city_key)
        return None, "error", UNEXPECTED_RESPONSE_MESSAGE, 502


def _current_payload(city_key: str):
    """Clima atual. Devolve (data, source, error, status)."""
    if city_key not in CITIES:
        return None, "error", "Cidade não suportada", 404

    cache_key = f"weather:{city_key}"
    cached = _cache_get(cache_key)
    if cached:
        return cached, "cache", None, 200

    # Mock determinístico e explicitamente marcado
    if not OPENWEATHER_API_KEY:
        c = CITIES[city_key]
        seed = _mock_seed(city_key, "weather")
        mains = ["Clear", "Clouds", "Rain", "Thunderstorm"]
        labels = ["Céu limpo", "Nublado", "Chuva", "Trovoada"]
        idx = seed % len(mains)
        data = {
            "city": c["name"],
            "city_key": city_key,
            "temperature": round(20 + (seed % 15), 1),
            "humidity": 50 + (seed % 40),
            "pressure": 1010 + (seed % 20),
            "wind_speed": round(3 + (seed % 15), 1),
            "visibility": 8000 + (seed % 5000),
            "condition": labels[idx],
            "condition_main": mains[idx],
            "uvi": round((_mock_seed(city_key, "uv") % 120) / 10, 1),
            "is_mock": True,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        _cache_set(cache_key, data, "weather")
        return data, "mock", None, 200

    # Modo real: chamar OpenWeatherMap
    try:
        c = CITIES[city_key]
        owm = _owm_json(f"{OWM_BASE}/weather", {
            "lat": c["lat"],
            "lon": c["lon"],
            "units": "metric",
            "lang": "pt",
        })
        weather = (owm.get("weather") or [{}])[0]

        data = {
            "city": owm.get("name", c["name"]),
            "city_key": city_key,
            "temperature": owm["main"]["temp"],
            "feels_like": owm["main"].get("feels_like"),
            "humidity": owm["main"]["humidity"],
            "pressure": owm["main"]["pressure"],
            "wind_speed": owm["wind"]["speed"],
            "visibility": owm.get("visibility"),
            "condition": weather.get("description", "Unknown"),
            "condition_main": weather.get("main", "Unknown"),
            "is_mock": False,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        # UV é complementar: se falhar, o clima atual continua a responder
        uv_data, _, _, _ = _uv_payload(city_key)
        data["uvi"] = uv_data.get("uvi") if uv_data else None
        _cache_set(cache_key, data, "weather")
        return data, "openweathermap", None, 200

    except UpstreamError:
        # Upstream falhou -> 502, NUNCA dados inventados nem detalhes internos
        return None, "error", UPSTREAM_ERROR_MESSAGE, 502
    except (KeyError, TypeError, ValueError):
        logger.exception("Resposta meteorológica inesperada da OWM para %s", city_key)
        return None, "error", UNEXPECTED_RESPONSE_MESSAGE, 502


@app.route("/api/weather/<city_key>", methods=["GET"])
def get_weather(city_key):
    """Clima atual. Mock determinístico se sem chave; 502 se upstream falhar."""
    data, source, error, status = _current_payload(city_key)
    if status == 200:
        return _api_response(True, data=data, source=source)
    return _api_response(False, error=error, source=source, status=status)


@app.route("/api/uv/<city_key>", methods=["GET"])
def get_uv(city_key):
    """Índice UV atual. Mock determinístico se sem chave; 502 se upstream falhar."""
    data, source, error, status = _uv_payload(city_key)
    if status == 200:
        return _api_response(True, data=data, source=source)
    return _api_response(False, error=error, source=source, status=status)


def _forecast_day_label(day: date, today: date) -> str:
    """Rótulo do dia no fuso local: Hoje, Amanhã ou dd/mm."""
    if day == today:
        return "Hoje"
    if (day - today).days == 1:
        return "Amanhã"
    return day.strftime("%d/%m")


def _forecast_payload(city_key: str):
    """Previsão de 5 dias agregada por data local (Africa/Maputo)."""
    if city_key not in CITIES:
        return None, "error", "Cidade não suportada", 404

    cache_key = f"forecast:{city_key}"
    cached = _cache_get(cache_key)
    if cached:
        return cached, "cache", None, 200

    today = datetime.now(LOCAL_TZ).date()

    if not OPENWEATHER_API_KEY:
        c = CITIES[city_key]
        seed = _mock_seed(city_key, "forecast")
        mains = ["Clear", "Clouds", "Rain", "Thunderstorm", "Drizzle"]
        labels = ["Céu limpo", "Nublado", "Chuva", "Trovoada", "Chuva fraca"]
        days = []
        for i in range(5):
            day_seed = seed + i * 7919
            idx = day_seed % len(mains)
            days.append({
                "day": _forecast_day_label(today + timedelta(days=i), today),
                "max_temp": round(25 + (day_seed % 10) + i, 1),
                "min_temp": round(18 + (day_seed % 8) - i, 1),
                "condition": labels[idx],
                "condition_main": mains[idx],
                "rainfall_mm": round((day_seed % 20) / 2, 1),
            })
        data = {
            "city": c["name"],
            "city_key": city_key,
            "forecast": days,
            "is_mock": True,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        _cache_set(cache_key, data, "forecast")
        return data, "mock", None, 200

    # Modo real: agregar os intervalos de 3h por data local
    try:
        c = CITIES[city_key]
        owm = _owm_json(f"{OWM_BASE}/forecast", {
            "lat": c["lat"],
            "lon": c["lon"],
            "units": "metric",
            "lang": "pt",
        })

        buckets: dict = {}
        for item in owm.get("list", []):
            local_date = datetime.fromtimestamp(item["dt"], tz=LOCAL_TZ).date().isoformat()
            bucket = buckets.setdefault(local_date, {
                "max": [], "min": [], "rain": [], "conds": [], "concs": [],
            })
            bucket["max"].append(item["main"]["temp_max"])
            bucket["min"].append(item["main"]["temp_min"])
            bucket["rain"].append(item.get("rain", {}).get("3h", 0))
            weather = (item.get("weather") or [{}])[0]
            bucket["conds"].append(weather.get("description"))
            bucket["concs"].append(weather.get("main"))

        def dominant(values):
            values = [v for v in values if v]
            return max(set(values), key=values.count) if values else "Unknown"

        days = []
        for day_key, bucket in sorted(buckets.items())[:5]:
            day_date = date.fromisoformat(day_key)
            days.append({
                "day": _forecast_day_label(day_date, today),
                "max_temp": round(max(bucket["max"]), 1) if bucket["max"] else None,
                "min_temp": round(min(bucket["min"]), 1) if bucket["min"] else None,
                "condition": dominant(bucket["conds"]),
                "condition_main": dominant(bucket["concs"]),
                "rainfall_mm": round(sum(bucket["rain"]), 1),
            })

        data = {
            "city": c["name"],
            "city_key": city_key,
            "forecast": days,
            "is_mock": False,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        _cache_set(cache_key, data, "forecast")
        return data, "openweathermap", None, 200

    except UpstreamError:
        return None, "error", UPSTREAM_ERROR_MESSAGE, 502
    except (KeyError, TypeError, ValueError):
        logger.exception("Resposta de previsão inesperada da OWM para %s", city_key)
        return None, "error", UNEXPECTED_RESPONSE_MESSAGE, 502


@app.route("/api/forecast/<city_key>", methods=["GET"])
def forecast_weather(city_key):
    """Previsão 5 dias. Mock determinístico se sem chave; 502 se upstream falhar."""
    data, source, error, status = _forecast_payload(city_key)
    if status == 200:
        return _api_response(True, data=data, source=source)
    return _api_response(False, error=error, source=source, status=status)


@app.route("/api/dashboard", methods=["GET"])
def dashboard():
    """Visão consolidada: clima atual + previsão de uma cidade."""
    city_key = request.args.get("city", "maputo")
    current, source, error, status = _current_payload(city_key)
    if status != 200:
        return _api_response(False, error=error, source=source, status=status)

    forecast, _, f_error, f_status = _forecast_payload(city_key)
    if f_status != 200:
        return _api_response(False, error=f_error, source="error", status=f_status)

    data = dict(current)
    data["forecast"] = forecast["forecast"]
    return _api_response(True, data=data, source=source)


# Compatibilidade com os nomes em português usados pela navegação
@app.route("/api/cidades", methods=["GET"])
def list_cities_pt():
    return list_cities()


@app.route("/api/previsao", methods=["GET"])
def forecast_page_pt():
    city_key = request.args.get("city", "maputo")
    return forecast_weather(city_key)


# Compatibilidade com as URLs antigas (/weather/<city>, /forecast/<city>)
@app.route("/weather/<city_key>", methods=["GET"])
def weather_legacy(city_key):
    return get_weather(city_key)


@app.route("/forecast/<city_key>", methods=["GET"])
def forecast_legacy(city_key):
    return forecast_weather(city_key)


@app.route("/api/layers/config", methods=["GET"])
def layers_config():
    """Configuração das camadas do mapa. Os tiles são servidos pelo proxy interno."""
    layers = {
        "temp": {"name": "Temperatura", "default": True},
        "wind": {"name": "Vento", "default": False},
        "precipitation": {"name": "Chuva", "default": False},
        "clouds": {"name": "Nuvens", "default": False},
        "pressure": {"name": "Pressão", "default": False},
    }
    config = {
        "default_active": "temp",
        "total_layers": len(layers),
        "tile_url_template": "/api/tiles/{layer}/{z}/{x}/{y}.png",
    }
    return _api_response(True, data={"layers": layers, "config": config}, source="layers")


@app.route("/api/tiles/<layer>/<z>/<x>/<y>.png", methods=["GET"])
def tile_proxy(layer, z, x, y):
    """Proxy de tiles da OWM — a chave fica no servidor, nunca vai ao cliente."""
    if layer not in VALID_TILE_LAYERS:
        return _api_response(False, error="Camada inválida", source="error", status=400)

    try:
        zi, xi, yi = int(z), int(x), int(y)
    except (TypeError, ValueError):
        return _api_response(False, error="Coordenadas de tile inválidas", source="error", status=400)
    if zi < 0 or zi > 18 or xi < 0 or yi < 0 or xi >= 2 ** zi or yi >= 2 ** zi:
        return _api_response(False, error="Coordenadas de tile inválidas", source="error", status=400)

    if not OPENWEATHER_API_KEY:
        return _api_response(False, error="Camadas meteorológicas indisponíveis sem chave da API",
                             source="error", status=503)

    cache_key = f"tile:{layer}:{zi}:{xi}:{yi}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return Response(cached, content_type="image/png",
                        headers={"Cache-Control": "public, max-age=600"})

    try:
        resp = _owm_get(f"{OWM_TILE_BASE}/{layer}_new/{zi}/{xi}/{yi}.png", timeout=10)
    except UpstreamError:
        return _api_response(False, error="Tile indisponível", source="error", status=502)

    tile = resp.content
    if not tile:
        return _api_response(False, error="Tile indisponível", source="error", status=502)
    _cache_set(cache_key, tile, "tile")
    return Response(tile, content_type="image/png",
                    headers={"Cache-Control": "public, max-age=600"})


@app.route("/api/search", methods=["GET"])
def search_cities():
    """Busca cidades por nome."""
    q = request.args.get("q", "", type=str).strip().lower()
    if len(q) < 2:
        return _api_response(True, data=[], source="search")

    matching = []
    for key, c in CITIES.items():
        if q in c["name"].lower() or q in key:
            matching.append({
                "key": key,
                "name": c["name"],
                "province": c["province"],
                "lat": c["lat"],
                "lon": c["lon"],
            })
    return _api_response(True, data=matching[:5], source="search")


# ============================================================================
# Frontend Routes
# ============================================================================

@app.route("/", methods=["GET"])
def index():
    return send_from_directory(str(FRONTEND_DIR), "index.html")


@app.route("/map", methods=["GET"])
def map_view():
    return send_from_directory(str(FRONTEND_DIR), "map.html")


@app.route("/favicon.ico", methods=["GET"])
def favicon():
    return send_from_directory(str(FRONTEND_DIR), "favicon.svg", mimetype="image/svg+xml")


@app.route("/<path:filename>", methods=["GET"])
def static_files(filename):
    return send_from_directory(str(FRONTEND_DIR), filename)


# ============================================================================
# Cabeçalhos de segurança e cache
# ============================================================================

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: https://tile.openweathermap.org https://*.tile.openstreetmap.org; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if response.mimetype == "text/html":
        response.headers.setdefault("Content-Security-Policy", CSP_POLICY)
    return response


@app.after_request
def disable_conditional_get(response):
    """Remove ETag/Last-Modified de HTML e assets estáticos do frontend.

    Um 304 sem corpo confunde clientes que não revalidam (IDE, preview, alguns
    HTTP clients). O custo é recarregar estes ficheiros pequenos; os tiles
    mantêm a própria cache (max-age=600).
    """
    if request.method == "GET" and (
        request.path in ("/", "/map", "/index.html", "/map.html")
        or request.path.startswith(("/js/", "/css/", "/assets/", "/vendor/"))
    ):
        response.headers.pop("ETag", None)
        response.headers.pop("Last-Modified", None)
        response.headers["Cache-Control"] = "no-store"
    return response


# ============================================================================
# Error Handlers (JSON em todas as rotas)
# ============================================================================

def _is_api_request() -> bool:
    return request.path.startswith("/api/")


@app.errorhandler(400)
def bad_request(error):
    return _api_response(False, error="Pedido inválido", source="error", status=400)


@app.errorhandler(404)
def not_found(error):
    message = "Endpoint não encontrado" if _is_api_request() else "Página não encontrada"
    return _api_response(False, error=message, source="error", status=404)


@app.errorhandler(405)
def method_not_allowed(error):
    response, status = _api_response(False, error="Método não permitido", source="error", status=405)
    if getattr(error, "valid_methods", None):
        response.headers["Allow"] = ", ".join(sorted(error.valid_methods))
    return response, status


@app.errorhandler(429)
def too_many_requests(error):
    return _api_response(False, error="Demasiados pedidos. Tente novamente mais tarde.",
                         source="error", status=429)


@app.errorhandler(500)
def internal_error(error):
    logger.exception("Erro interno não tratado em %s", request.path)
    return _api_response(False, error="Erro interno do servidor", source="error", status=500)


# ============================================================================
# Main
# ============================================================================

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    # NUNCA bind 0.0.0.0 em produção
    host = "127.0.0.1" if FLASK_ENV == "production" else "0.0.0.0"
    port = int(os.getenv("PORT", 5000))

    print("Iniciando Weather MZ")
    print(f"  Env: {FLASK_ENV}")
    print(f"  Debug: {FLASK_DEBUG}")
    print(f"  API Key: {'configurada' if OPENWEATHER_API_KEY else 'NÃO configurada (mock)'}")
    print(f"  Host: {host}:{port}")
    print(f"  Cidades: {len(CITIES)}")

    app.run(host=host, port=port, debug=FLASK_DEBUG)
