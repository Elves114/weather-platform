# Weather MZ — Plataforma Meteorológica de Moçambique

Plataforma web full-stack para consultar o clima atual e a previsão de 5 dias de 10 cidades de Moçambique, com um mapa interativo em camadas (estilo Windy). O backend Flask consome a OpenWeatherMap; o frontend é HTML/CSS/JS vanilla, sem build.

## Funcionalidades

### Dashboard (`/`)
- Condições atuais: temperatura, sensação térmica, humidade, vento, pressão, visibilidade e índice UV (quando a API devolve).
- Previsão de 5 dias com gráfico combinado: linha suave de temperatura máxima e barras de chuva.
- Pesquisa de cidades, vista "Cidades" e vista "Previsão".
- Temas "Lite mode" e "Dark mode z", com a escolha guardada em `localStorage`.
- Estado mock explícito (`is_mock: true`) quando não há chave válida.

### Mapa (`/map`)
- Mapa Leaflet com 5 camadas da OpenWeatherMap: temperatura, vento, precipitação, nuvens e pressão.
- Marcadores para 10 cidades, pesquisa, seletor de camadas e timeline de previsão.
- Proxy de tiles no backend: a chave da API nunca é enviada ao navegador.

## Stack

- Python 3.10+ e Flask 3
- Flask-CORS, python-dotenv e requests
- HTML/CSS/JS vanilla; Leaflet 1.9.4 via CDN no mapa; gráfico SVG nativo no dashboard (sem Chart.js)
- OpenWeatherMap: weather current, forecast 5 dias/3h e tile layers (via proxy)

## Estrutura

```
weather-platform/
├── backend/
│   ├── app.py               # API e lógica de dados (único entry point)
│   └── requirements.txt
├── frontend/
│   ├── index.html           # Dashboard (auto-contido)
│   └── map.html             # Mapa Leaflet (auto-contido; Leaflet via CDN)
├── cities.json              # 10 cidades e coordenadas
├── .env.example
├── .gitignore
├── LICENSE
└── README.md
```

Não há build step: `backend/app.py` serve `frontend/index.html` e `frontend/map.html`.

## Instalação

```bash
cd weather-platform
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r backend/requirements.txt
cp .env.example .env
```

Edite `.env` e preencha:

```bash
OPENWEATHER_API_KEY=...          # obrigatória para dados reais
FLASK_ENV=development
FLASK_DEBUG=1
SECRET_KEY=...                   # gere: python -c "import secrets; print(secrets.token_hex(32))"
CORS_ORIGINS=http://localhost:5000,http://127.0.0.1:5000
```

Inicie:

```bash
python backend/app.py
```

Abra <http://localhost:5000> (dashboard) ou <http://localhost:5000/map> (mapa).

Sem `OPENWEATHER_API_KEY`, a aplicação arranca em modo mock (dados determinísticos, `is_mock: true`), útil para desenvolvimento/demonstração. Com uma chave inválida, as chamadas de dados devolvem 502.

## Variáveis de ambiente

| Variável | Descrição | Obrigatória |
|---|---|---|
| `OPENWEATHER_API_KEY` | Chave da OpenWeatherMap | Sim (para dados reais) |
| `SECRET_KEY` | Chave secreta da Flask | Recomendada (em produção, sim) |
| `FLASK_ENV` | Ambiente (`development`/`production`) | Não |
| `FLASK_DEBUG` | Debug (`1`/`0`) | Não |
| `CORS_ORIGINS` | Origens CORS permitidas | Não |

O `.env` tem de estar na raiz do projeto (o backend carrega `.env` a partir daqui). Nunca comite `.env`; use `.env.example`.

## API

Base: `http://localhost:5000`. Formato consistente: `{success, data, error, source}`.

| Endpoint | Descrição |
|---|---|
| `GET /api/health` | Estado da aplicação e modo (real/mock) |
| `GET /api/dashboard?city=maputo` | Clima atual + previsão 5 dias (usado pelo dashboard) |
| `GET /api/cidades` | 10 cidades (alias: `/api/cities`) |
| `GET /api/previsao?city=maputo` | Previsão de 5 dias em português |
| `GET /api/weather/<city>` | Clima atual (compatibilidade) |
| `GET /api/forecast/<city>` | Previsão de 5 dias (compatibilidade) |
| `GET /api/search?q=map` | Busca de cidades |
| `GET /api/layers/config` | Configuração das camadas de tiles |
| `GET /api/tiles/<layer>/<z>/<x>/<y>.png` | Proxy de tiles (temp/wind/precipitation/clouds/pressure) |
| `GET /` e `GET /map` | Frontends |

Chaves de cidade: `maputo`, `matola`, `beira`, `nampula`, `chimoio`, `nacala`, `quelimane`, `tete`, `pemba`, `xai-xai` (ver `cities.json`).

Exemplo:

```bash
curl "http://localhost:5000/api/dashboard?city=maputo"
curl "http://localhost:5000/api/previsao?city=nampula"
```

## Segurança

- A chave da OpenWeatherMap fica só no servidor (`.env`) e nunca no frontend.
- Os tiles são servidos pelo backend (`/api/tiles`), sem `appid` no navegador.
- `.env` e `.venv` estão no `.gitignore`.

## Limitações

- O endpoint de weather atual da OpenWeatherMap não devolve índice UV; o cartão mostra "—" (não inventado). Para UV, use One Call 3.0 ou endpoint dedicado.
- Chave gratuita: limites de requisições; o backend cacheia clima/cidades 5 min, previsão 10 min e health 1 min.
- O mapa depende de CDN (Leaflet) e dos tiles da OpenWeatherMap (internet).
- O modo mock é simulação, não dado real.

## Licença

MIT — ver `LICENSE`.