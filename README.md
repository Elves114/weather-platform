# Weather MZ — Clima e previsão de Moçambique

Aplicação web full-stack para consultar o clima atual e a previsão de 5 dias
das 10 principais cidades de Moçambique, com um mapa interativo em camadas.
O backend é Flask e consome a OpenWeatherMap; o frontend é HTML/CSS/JS vanilla,
sem passo de build. Sem chave da API, a aplicação arranca em modo mock explícito.

## Funcionalidades

### Painel (`/`)
- Condições atuais: temperatura, sensação térmica, humidade, vento (km/h),
  pressão, visibilidade e índice UV com categoria (Baixo a Extremo).
- Previsão de 5 dias agregada por data local (`Africa/Maputo`), com gráfico SVG
  nativo: linha suave de temperatura máxima, barras de chuva, tooltip por dia e
  exploração por teclado (setas, Home, End, Escape) com tabela equivalente para
  leitores de ecrã.
- Pesquisa de cidades com combobox acessível (setas + Enter), vista "Cidades" e
  vista "Previsão".
- Temas claro e escuro (`localStorage`), com preferência aplicada antes do
  primeiro paint.
- Estados de carregamento (skeleton), erro com botão "Tentar novamente" e
  cancelamento de pedidos antigos ao trocar de cidade.
- Modo mock identificado na interface (`is_mock: true`).

### Mapa (`/map`)
- Leaflet 1.9.4 servido localmente (`frontend/vendor/leaflet/`, sem CDN), com
  mapa base OpenStreetMap.
- Cinco camadas da OpenWeatherMap: temperatura, vento, chuva, nuvens e pressão,
  servidas pelo proxy do backend (a chave nunca chega ao navegador).
- Marcadores e lista das 10 cidades a partir de `cities.json` (`/api/cities`),
  com popup e ligação para o painel de cada cidade.
- Pesquisa de cidades (`/api/search`) e seletor de camadas lido de
  `/api/layers/config`.
- Tema sincronizado com o painel e layout responsivo (lista lateral no desktop,
  empilhada no telemóvel).

## Stack

- Python 3.10+ e Flask 3
- Flask-CORS, python-dotenv e requests
- HTML/CSS/JS vanilla; gráfico SVG nativo; Leaflet 1.9.4 vendorizado
- OpenWeatherMap: clima atual, previsão 5 dias/3h, índice UV e tile layers

## Estrutura

```
weather-platform/
├── backend/
│   ├── app.py               # API, proxy de tiles e serving do frontend
│   └── requirements.txt
├── frontend/
│   ├── index.html           # Painel (CSS/JS inline)
│   ├── map.html             # Mapa Leaflet
│   ├── favicon.svg
│   ├── og-image.png         # Imagem Open Graph 1200×630
│   └── vendor/leaflet/      # Leaflet 1.9.4 local (js, css, imagens)
├── tests/
│   └── test_app.py          # Testes do backend (unittest, sem rede)
├── cities.json              # 10 cidades e coordenadas (fonte única)
├── .env.example
├── .gitignore
├── LICENSE
└── README.md
```

Não há build step: `backend/app.py` serve `frontend/index.html`,
`frontend/map.html` e os assets estáticos.

## Instalação

```bash
cd weather-platform
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r backend/requirements.txt
cp .env.example .env
```

Se o `.venv` foi criado com `uv venv` sem `--seed`, ele não inclui `pip`. Nesse
caso use `uv venv --seed .venv` ou `python3 -m venv .venv`.

Edite `.env` (não comite este ficheiro):

```bash
OPENWEATHER_API_KEY=...          # necessária para dados reais
FLASK_ENV=development
FLASK_DEBUG=0                    # 1 só para auto-reload local
SECRET_KEY=...                   # gere: python -c "import secrets; print(secrets.token_hex(32))"
CORS_ORIGINS=http://localhost:5000,http://127.0.0.1:5000
```

Inicie:

```bash
python backend/app.py
```

Abra <http://localhost:5000> (painel) ou <http://localhost:5000/map> (mapa).

Sem `OPENWEATHER_API_KEY`, a aplicação arranca em modo mock (dados
determinísticos, `is_mock: true`), útil para desenvolvimento. Com uma chave
inválida, os endpoints de dados devolvem 502 com uma mensagem genérica.

## Testes

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Os testes usam o cliente de testes da Flask e substituem as chamadas à
OpenWeatherMap; não precisam de rede nem de chave real.

## Variáveis de ambiente

| Variável | Descrição | Obrigatória |
|---|---|---|
| `OPENWEATHER_API_KEY` | Chave da OpenWeatherMap | Sim (para dados reais) |
| `SECRET_KEY` | Chave secreta da Flask | Recomendada (em produção, sim) |
| `FLASK_ENV` | Ambiente (`development`/`production`) | Não |
| `FLASK_DEBUG` | Auto-reload (`1`/`0`) | Não |
| `CORS_ORIGINS` | Origens CORS permitidas, separadas por vírgula | Não |

O `.env` tem de estar na raiz do projeto. Nunca coloque a chave em ficheiros do
IDE (`.idea/`, `.vscode/`) nem em run configurations: o backend já carrega o
`.env` automaticamente.

## API

Base: `http://localhost:5000`. Respostas JSON no formato
`{success, data, error, source}`; erros 400/404/405/429/500 também são JSON.

| Endpoint | Descrição |
|---|---|
| `GET /api/health` | Estado da aplicação e se há chave configurada |
| `GET /api/dashboard?city=maputo` | Clima atual + índice UV + previsão 5 dias |
| `GET /api/cities` | 10 cidades (alias em português: `/api/cidades`) |
| `GET /api/forecast/<city>` | Previsão de 5 dias (alias: `/api/previsao?city=...`) |
| `GET /api/weather/<city>` | Clima atual (inclui `uvi`) |
| `GET /api/uv/<city>` | Índice UV via OpenWeatherMap `/data/2.5/uvi` |
| `GET /api/search?q=map` | Pesquisa de cidades (até 5 resultados) |
| `GET /api/layers/config` | Configuração das camadas e template do proxy de tiles |
| `GET /api/tiles/<layer>/<z>/<x>/<y>.png` | Proxy de tiles (`temp`, `wind`, `precipitation`, `clouds`, `pressure`) |
| `GET /` e `GET /map` | Painel e mapa |
| `GET /weather/<city>` e `/forecast/<city>` | URLs antigas mantidas por compatibilidade |

Chaves de cidade: `maputo`, `matola`, `beira`, `nampula`, `chimoio`, `nacala`,
`quelimane`, `tete`, `pemba`, `xai-xai` (ver `cities.json`).

```bash
curl "http://localhost:5000/api/dashboard?city=maputo"
curl "http://localhost:5000/api/previsao?city=nampula"
```

## Segurança e privacidade

- A chave da OpenWeatherMap fica só no servidor (`.env`); os erros do upstream
  são registados sem URL/chave e o cliente recebe apenas uma mensagem genérica.
- Os tiles são servidos pelo backend (`/api/tiles`), com validação de camada e
  coordenadas (`z` 0–18, `x`/`y` dentro do intervalo do zoom) e cache em memória
  com limite de entradas.
- Cabeçalhos HTTP: `Content-Security-Policy` nas páginas HTML,
  `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` e
  `Referrer-Policy: strict-origin-when-cross-origin`.
- O servidor de desenvolvimento da Flask não deve ser usado em produção. Para
  produção, use um WSGI como o gunicorn (ex.: `gunicorn -w 2 -b 127.0.0.1:5000 'backend.app:app'`
  a partir da raiz), com `FLASK_ENV=production`, `FLASK_DEBUG=0`, `SECRET_KEY`
  estável e HTTPS à frente. O cache é em memória por processo.

## Limitações conhecidas

- O índice UV vem de `/data/2.5/uvi`; se falhar, o painel mostra "—" sem
  derrubar o clima atual. A previsão de 5 dias é agregada por data local a
  partir dos intervalos de 3 horas da OWM (o primeiro dia pode ter menos horas).
- A chave gratuita da OpenWeatherMap tem limites de pedidos. O cache em memória
  guarda clima 5 min, previsão/UV/tiles 10 min, cidades 5 min e health 1 min.
- O mapa precisa de internet para os tiles do OpenStreetMap e da OpenWeatherMap;
  a biblioteca Leaflet, os ícones e o restante interface são locais.
- O modo mock é uma simulação determinística, não são dados reais.
- As tags Open Graph usam caminhos relativos (`/og-image.png`); ao publicar num
  domínio, substitua-as por URLs absolutas para melhor pré-visualização em redes
  sociais.

## Licença

MIT — ver `LICENSE`.
