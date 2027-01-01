"""
backend/app.py - Backend consolidado para Weather Platform Moçambique
Arquitetura: Flask + blueprint único, cities.json como fonte única
"""

import os
import json
import hashlib
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory, Response
from flask_cors import CORS
from dotenv import load_dotenv

# Carregar .env
load_dotenv(Path(__file__).parent.parent / ".env")

# Caminhos
BASE_DIR = Path(__file__).parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
CITIES_FILE = BASE_DIR / "cities.json"

# Configuração
OPENWEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY", "").strip()
FLASK_ENV = os.getenv("FLASK_ENV", "development")
FLASK_DEBUG = os.getenv("FLASK_DEBUG", "0") == "1"
SECRET_KEY = os.getenv("SECRET_KEY", "")
CORS_ORIGINS = os.getenv("CORS_ORIGINS", "http://localhost:5000").split(",")

# SECRET_KEY não é usado em sessões, mas precisa de valor estável se houver cookies.
if not SECRET_KEY:
    SECRET_KEY = secrets.token_hex(32)
    print("⚠️ SECRET_KEY indefinido — gerada chave efémera de processo. Defina no .env para produção.")

if FLASK_DEBUG and FLASK_ENV == "production":
    raise RuntimeError("FLASK_DEBUG não pode estar ativo em produção")

# Carregar cidades
with open(CITIES_FILE, "r", encoding="utf-8") as f:
    CITIES_DATA = json.load(f)

CITIES = {c["key"]: c for c in CITIES_DATA["cities"]}

# Cache em memória (simplificado)
_cache = {}
CACHE_TTL = {
    "weather": 300,      # 5 min
    "forecast": 600,     # 10 min
    "cities": 300,       # 5 min
    "health": 60,        # 1 min
}

def _cache_get(key: str, ttl_key: str):
    """Obter do cache se válido."""
    if key in _cache:
        data, ts = _cache[key]
        if time.time() - ts < CACHE_TTL[ttl_key]:
            return data
    return None

def _cache_set(key: str, data, ttl_key: str):
    """Guardar no cache."""
    _cache[key] = (data, time.time())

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
    cached = _cache_get(cache_key, "health")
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
    cached = _cache_get(cache_key, "cities")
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


def _current_payload(city_key: str):
    """Clima atual. Devolve (data, source, error, status)."""
    if city_key not in CITIES:
        return None, "error", "Cidade não suportada", 404

    cache_key = f"weather:{city_key}"
    cached = _cache_get(cache_key, "weather")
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
            "is_mock": True,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        _cache_set(cache_key, data, "weather")
        return data, "mock", None, 200

    # Modo real: chamar OpenWeatherMap
    try:
        import requests
        url = "https://api.openweathermap.org/data/2.5/weather"
        params = {
            "lat": CITIES[city_key]["lat"],
            "lon": CITIES[city_key]["lon"],
            "appid": OPENWEATHER_API_KEY,
            "units": "metric",
            "lang": "pt",
        }
        resp = requests.get(url, params=params, timeout=10)
        resp.raise_for_status()
        owm = resp.json()
        weather = (owm.get("weather") or [{}])[0]

        data = {
            "city": owm.get("name", CITIES[city_key]["name"]),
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
        _cache_set(cache_key, data, "weather")
        return data, "openweathermap", None, 200

    except Exception as e:
        # Upstream falhou -> 502, NUNCA dados inventados
        return None, "error", f"Upstream OpenWeatherMap indisponível: {str(e)}", 502


@app.route("/api/weather/<city_key>", methods=["GET"])
def get_weather(city_key):
    """Clima atual. Mock determinístico se sem chave; 502 se upstream falhar."""
    data, source, error, status = _current_payload(city_key)
    if status == 200:
        return _api_response(True, data=data, source=source)
    return _api_response(False, error=error, source=source, status=status)


def _forecast_payload(city_key: str):
    """Previsão de 5 dias agregada por data. Devolve (data, source, error, status)."""
    if city_key not in CITIES:
        return None, "error", "Cidade não suportada", 404

    cache_key = f"forecast:{city_key}"
    cached = _cache_get(cache_key, "forecast")
    if cached:
        return cached, "cache", None, 200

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
                "day": "Hoje" if i == 0 else ("Amanhã" if i == 1 else f"Dia {i + 1}"),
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

    # Modo real: agregar os intervalos de 3h por data
    try:
        import requests
        url = "https://api.openweathermap.org/data/2.5/forecast"
        params = {
            "lat": CITIES[city_key]["lat"],
            "lon": CITIES[city_key]["lon"],
            "appid": OPENWEATHER_API_KEY,
            "units": "metric",
            "lang": "pt",
        }
        resp = requests.get(url, params=params, timeout=10)
        resp.raise_for_status()
        owm = resp.json()

        buckets = {}
        for item in owm.get("list", []):
            dt = datetime.fromtimestamp(item["dt"], tz=timezone.utc)
            bucket = buckets.setdefault(dt.date().isoformat(), {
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
        for i, (day_key, bucket) in enumerate(sorted(buckets.items())[:5]):
            days.append({
                "day": "Hoje" if i == 0 else ("Amanhã" if i == 1 else datetime.fromisoformat(day_key).strftime("%d/%m")),
                "max_temp": round(max(bucket["max"]), 1) if bucket["max"] else None,
                "min_temp": round(min(bucket["min"]), 1) if bucket["min"] else None,
                "condition": dominant(bucket["conds"]),
                "condition_main": dominant(bucket["concs"]),
                "rainfall_mm": round(sum(bucket["rain"]), 1),
            })

        data = {
            "city": CITIES[city_key]["name"],
            "city_key": city_key,
            "forecast": days,
            "is_mock": False,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        _cache_set(cache_key, data, "forecast")
        return data, "openweathermap", None, 200

    except Exception as e:
        return None, "error", f"Upstream OpenWeatherMap indisponível: {str(e)}", 502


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
    """Configurações de camadas do mapa. URLs apontam para proxy interno."""
    layers = {
        "temp": {"name": "Temperatura", "default": True},
        "wind": {"name": "Vento", "default": False},
        "precipitation": {"name": "Chuva", "default": False},
        "clouds": {"name": "Nuvens", "default": False},
        "pressure": {"name": "Pressão", "default": False},
    }
    config = {"default_active": "temp", "total_layers": 5}
    return _api_response(True, data={"layers": layers, "config": config}, source="layers")


@app.route("/api/tiles/<layer>/<z>/<x>/<y>.png", methods=["GET"])
def tile_proxy(layer, z, x, y):
    """Proxy de tiles - chave fica no servidor, nunca vai ao cliente."""
    if not OPENWEATHER_API_KEY:
        return _api_response(False, error="API key não configurada", source="error", status=503)

    valid_layers = {"temp", "wind", "precipitation", "clouds", "pressure"}
    if layer not in valid_layers:
        return _api_response(False, error="Camada inválida", source="error", status=400)

    try:
        import requests
        url = f"https://tile.openweathermap.org/map/{layer}_new/{z}/{x}/{y}.png"
        params = {"appid": OPENWEATHER_API_KEY}
        resp = requests.get(url, params=params, timeout=10)
        resp.raise_for_status()
        return Response(
            resp.content,
            content_type="image/png",
            headers={"Cache-Control": "public, max-age=600"},
        )
    except Exception:
        return _api_response(False, error="Tile indisponível", source="error", status=502)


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


@app.route("/<path:filename>", methods=["GET"])
def static_files(filename):
    return send_from_directory(str(FRONTEND_DIR), filename)


# ============================================================================
# Cache: evita 304 com corpo vazio em páginas/assets (IDE / preview)
# ============================================================================

@app.after_request
def disable_conditional_get(response):
    """Remove ETag/Last-Modified de HTML e assets estáticos.

    Um 304 sem corpo confunde clientes que não revalidam (IDE, preview, alguns
    HTTP clients). O custo é recarregar estes ficheiros pequenos; os tiles
    mantêm a própria cache (max-age=600).
    """
    if request.method == "GET" and (
        request.path == "/" or request.path == "/map"
        or request.path.startswith(("/js/", "/css/", "/assets/"))
    ):
        response.headers.pop("ETag", None)
        response.headers.pop("Last-Modified", None)
        response.headers["Cache-Control"] = "no-store"
    return response


# ============================================================================
# Error Handlers (JSON em todas as rotas)
# ============================================================================

@app.errorhandler(404)
def not_found(error):
    if request.path.startswith("/api/"):
        return _api_response(False, error="Endpoint não encontrado", source="error", status=404)
    return _api_response(False, error="Página não encontrada", source="error", status=404)


@app.errorhandler(500)
def internal_error(error):
    return _api_response(False, error="Erro interno do servidor", source="error", status=500)


# ============================================================================
# Main
# ============================================================================

if __name__ == "__main__":
    # NUNCA bind 0.0.0.0 em produção
    host = "127.0.0.1" if FLASK_ENV == "production" else "0.0.0.0"
    port = int(os.getenv("PORT", 5000))

    print(f"Iniciando Weather Platform Moçambique")
    print(f"  Env: {FLASK_ENV}")
    print(f"  Debug: {FLASK_DEBUG}")
    print(f"  API Key: {'configurada' if OPENWEATHER_API_KEY else 'NÃO configurada (mock)'}")
    print(f"  Host: {host}:{port}")
    print(f"  Cidades: {len(CITIES)}")

    app.run(host=host, port=port, debug=FLASK_DEBUG)