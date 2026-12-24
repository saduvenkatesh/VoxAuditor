# Vox Auditor

> **A containerized microservices & local RAG platform for turning messy customer reviews into trend intelligence and strictly grounded, citation-backed Q&A — with zero external API keys.**

[![Live Demo](https://img.shields.io/badge/Live%20Demo-vox--auditor.onrender.com-46E3B7?logo=render&logoColor=white)](https://vox-auditor.onrender.com)
![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![Vite](https://img.shields.io/badge/Vite-8-646CFF?logo=vite&logoColor=white)
![ChromaDB](https://img.shields.io/badge/ChromaDB-1.0.12-orange)
![ONNX](https://img.shields.io/badge/ONNX-all--MiniLM--L6--v2-005CED?logo=onnx&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-3-003B57?logo=sqlite&logoColor=white)

> **Live Demo:** https://vox-auditor.onrender.com *(Hosted on Render Free Tier — first visit after 15 min idle may take ~30–60s to wake up.)*

---

## Project Overview

Product and QA teams receive thousands of unstructured, typo-ridden customer reviews across e-commerce platforms. **Vox Auditor** solves two core challenges:

1. **Proactive Defect Detection:** Automatically categorizes raw reviews, tracks month-over-month (MoM) complaint velocity, and raises anomaly alerts for rapidly rising, low-rated defects.
2. **Hallucination-Free Q&A:** Lets stakeholders ask natural-language questions (*"Is the switch melting issue getting worse over time?"*) and returns evidence-backed answers where every claim is tied to a specific `[Review #N]` citation. If the corpus lacks matching evidence, the agent explicitly responds *"I do not know"* rather than fabricating an answer.

Unlike thin LLM wrappers, Vox Auditor demonstrates **production-oriented backend architecture**: 5 decoupled FastAPI microservices behind an API Gateway, Gunicorn/Uvicorn process management, inter-service REST communication, persistent SQLite + ChromaDB storage, a React 19 dashboard with custom interactive SVG visualizations, and a multi-stage Docker + Nginx deployment.

---

## Key Features

### 1. Executive Analytics Dashboard
- Top-line KPI cards: total reviews ingested, overall brand rating, and active anomaly count.
- **Custom interactive SVG multi-series trend chart** tracking complaint volume over 12 months with clickable legend toggles and hover tooltips.
- **Automated Anomaly Alerts:** Flags any complaint category with rising MoM velocity (`> +10%`) and severe average rating (`< 2.5 / 5.0`).
- **Category Intelligence Table & Product Sentiment Index:** Breakdown of volume, average rating, negative feedback rate (`rating <= 2`), and MoM trend status (`Rising`, `Stable`, `Falling`).

### 2. Review Explorer
- Full-text search across review bodies and reviewer names.
- SQL-backed multi-facet filtering by **Product** (`Space Heater`, `Ceiling Fan`, `Air Purifier`), **Sentiment Tier** (`Critical 1–2★`, `Moderate 3★`, `Positive 4–5★`), and **Complaint Category Tag**.
- Inline highlighting of the detected complaint snippet inside each review transcript with server-side pagination.

### 3. Intelligence Agent (Local RAG Chat)
- Conversational Q&A interface with suggested quick-prompts for factual and temporal queries.
- **Live Execution Trace Panel:** Displays step-by-step agent reasoning (query classification, extracted entities, similarity scores, and threshold filtering).
- **Interactive Evidence Citations Panel:** Click any inline `#N` citation badge inside the agent's answer to smoothly scroll to and highlight the exact source review card with metadata (`review_id`, `product`, `model`, `rating`, `date`).
- **Explicit Hallucination-Blocked State:** Clearly indicates when a query fails the similarity threshold and is rejected due to insufficient evidence.

### 4. Architecture & Scale View
- Built-in visual explanation of the ingestion → clustering → vector indexing → semantic retrieval → citation synthesis pipeline, plus the production scaling blueprint.

---

## System Architecture

```mermaid
flowchart LR
    User["Browser"] -->|"HTTP :80"| Nginx["Nginx + React 19 Frontend<br/>(vox-frontend)"]
    Nginx -->|"proxy /api/*"| GW["API Gateway :8000<br/>(vox-gateway)"]

    GW -->|"GET /reviews"| RS["Review Store :8001<br/>(vox-review-store)"]
    GW -->|"GET /dashboard"| AN["Analytics :8003<br/>(vox-analytics)"]
    GW -->|"POST /qa"| QA["QA Agent :8004<br/>(vox-qa-agent)"]
    GW -->|"GET /index/status<br/>POST /index/build"| VS["Vector Search :8002<br/>(vox-vector-search)"]

    QA -->|"POST /search/semantic<br/>POST /search/temporal"| VS

    RS --> DB[("SQLite<br/>reviews.db")]
    AN --> DB
    VS --> DB
    VS --> Chroma[("ChromaDB<br/>chroma_db/")]
```

### Microservices Breakdown

| Service | Container | Port | Gunicorn Workers | Responsibility |
| --- | --- | :---: | :---: | --- |
| **Frontend** | `vox-frontend` | `80` | Nginx | Serves the built React 19 SPA and reverse-proxies `/api/*` requests to `gateway:8000`. |
| **API Gateway** | `vox-gateway` | `8000` | 2 | Single entry point for the frontend; routes requests via async `httpx` and exposes a fan-out `/health` check across all downstream services. |
| **Review Store** | `vox-review-store` | `8001` | 2 | Parameterized SQLite queries for multi-filter search, rating-tier filtering, and pagination. |
| **Vector Search** | `vox-vector-search` | `8002` | 1 | Loads `all-MiniLM-L6-v2` (384-dim embeddings) once per process, manages the ChromaDB HNSW cosine index, and serves semantic + temporal trend search. Sized to 1 worker to stay within RAM limits. |
| **Analytics** | `vox-analytics` | `8003` | 2 | SQL aggregations for KPIs, rating distributions, product breakdowns, monthly complaint trends, MoM velocity, and anomaly alerts. |
| **QA Agent** | `vox-qa-agent` | `8004` | 2 | Classifies queries (`factual`, `trend`, `comparative`), parses product/sentiment/month constraints, calls `vector-search` over HTTP (zero shared code coupling), and synthesizes citation-bound responses. |

All backend services communicate on the isolated Docker bridge network `vox-net`, and persistence is backed by the `shared-data` volume mounted at `/app/shared`.

---

## How the Local RAG & Anti-Hallucination Pipeline Works

1. **Data Enrichment (`shared/database.py`):** Regex-based complaint templates tag raw reviews (handling common typos such as `swich`, `noice`, `woble`, and `filtr`), extract the exact matching complaint sentence into `complaint_snippet`, and load indexed rows (`date`, `year_month`, `rating`, `product`) into SQLite.
2. **Vector Indexing (`services/vector_search/main.py`):** On startup (and whenever `reviews.db` changes or `/api/reindex` is called), enriched review documents are embedded locally with ChromaDB's built-in **ONNX Runtime** `all-MiniLM-L6-v2` (~79 MB, 384-dim vectors — no PyTorch required) and stored in ChromaDB using cosine distance (`hnsw:space: cosine`) with metadata (`product`, `model`, `rating`, `date`, `year_month`, `month`, `category_tag`).
3. **Query Classification & Entity Extraction (`services/qa_agent/main.py`):**
   - Routes queries containing temporal terms (`getting worse`, `over time`, `rising`, `trend`, `mom`, etc.) to **Trend Mode** (`/search/temporal`).
   - Routes factual (and currently comparative) queries to **Factual Mode** (`/search/semantic`).
   - Extracts product line, sentiment polarity, explicit month names, and seasons (`winter` → Nov–Feb, `summer` → Apr–Aug) as ChromaDB `where` metadata filters.
4. **Strict Grounding Guardrails:**
   - **Factual Mode** discards results with cosine similarity `< 0.25`.
   - **Trend Mode** discards results with cosine similarity `< 0.30`, buckets matches chronologically by `year_month`, and determines direction (`rising`, `declining`, `stable`) based on a `±15%` change threshold across recent months.
   - If zero reviews survive threshold filtering, the agent short-circuits with *"I do not know..."* and attaches zero citations.
   - Every complaint or praise point included in a response is bound to a numbered, deduplicated `[Review #N]` reference pointing to the raw review record.

---

## API Reference (via Gateway `:8000`)

Interactive OpenAPI docs are available at `http://localhost:8000/docs` when running locally.

| Method | Endpoint | Proxies To | Description |
| --- | --- | --- | --- |
| `GET` | `/health` | All 4 services | Fan-out health check returning `ok` or `degraded` plus per-service status. |
| `GET` | `/api/dashboard` | `analytics:8003/dashboard` | KPIs, rating distribution, product breakdown, monthly trends, and active anomaly alerts. |
| `GET` | `/api/reviews` | `review-store:8001/reviews` | Filtered & paginated reviews. Query params: `product`, `rating` (comma-separated, e.g. `1,2`), `category_tag`, `search`, `page`, `limit`. |
| `POST` | `/api/qa` | `qa-agent:8004/qa` | Body: `{ "query": "..." }`. Returns `answer`, `citations[]`, and `execution_steps[]`. |
| `GET` | `/api/index-status` | `vector-search:8002/index/status` | ChromaDB collection name, document count, embedding model, and last build timestamp. |
| `POST` | `/api/reindex` | `vector-search:8002/index/build` | Rebuilds the ChromaDB vector index from `shared/reviews.db`. |

---

## Dataset

The repository includes a reproducible, seeded synthetic dataset (`shared/reviews.json`, generated via `scripts/data_generator.py` with `random.seed(42)`) designed to mirror realistic, noisy e-commerce reviews with colloquial prefixes/suffixes, emojis, and intentional typos.

- **Total reviews:** 230 (`2025-07-19` to `2026-07-11`)
- **Products covered:**
  - **Space Heater** (80 reviews) — *Calido PTC 2000W, Solace 1500W Oil Filled, OFR 11 Wave*
  - **Ceiling Fan** (77 reviews) — *Florence 1200mm, Efficiencia Neo energy saving, Stealth Air Premium*
  - **Air Purifier** (73 reviews) — *Freshia AP-40, Freshia AP-20, Studio Meditate*
- **Tracked defect categories:** `Switch Melting`, `Blower Grinding Noise`, `Clicking Sound`, `Wobbling Regulator`, `Filter Light Bug`, `Chemical Odor` (plus `Praise` and `Other Complaints`).

---

## Tech Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | React 19, Vite 8, custom CSS glassmorphism UI, custom interactive SVG charting, Oxlint |
| **Backend** | Python 3.11, FastAPI, Pydantic v2, async `httpx`, Gunicorn + Uvicorn workers |
| **AI / NLP & Search** | `sentence-transformers` (`all-MiniLM-L6-v2`), ChromaDB 1.0.12 (HNSW cosine index), custom stemming & regex entity extraction |
| **Database** | SQLite 3 with indexes on `date`, `year_month`, `rating`, and `product` |
| **Infrastructure** | Docker, Docker Compose, multi-stage builds, Nginx reverse proxy |

---

## Getting Started

### Prerequisites
- [Docker & Docker Compose](https://docs.docker.com/get-docker/) (recommended), **or**
- Python 3.11+ and Node.js 18+ for local development.

### Option 1: Run with Docker Compose (Recommended)

1. **Clone the repository**
   ```bash
   git clone https://github.com/saduvenkatesh/VoxAuditor.git
   cd VoxAuditor
   ```

2. **Initialize the SQLite database** (since `shared/reviews.db` is gitignored)
   ```bash
   python shared/database.py
   ```

3. **Build and start all 6 containers**
   ```bash
   docker compose up --build
   ```
   > **Note:** On first startup, `vox-vector-search` downloads the `all-MiniLM-L6-v2` model (~90 MB) and builds the ChromaDB index inside the `shared-data` volume.

4. **Open the app**
   - **Frontend UI:** http://localhost
   - **API Gateway:** http://localhost:8000
   - **Swagger / OpenAPI Docs:** http://localhost:8000/docs
   - **Service Health Check:** http://localhost:8000/health

### Option 2: Run Locally on Windows (PowerShell)

```powershell
# 1. Create virtual environment and install backend dependencies
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

# 2. Seed SQLite from shared/reviews.json
.venv\Scripts\python shared\database.py

# 3. Launch all 5 Python microservices (opens separate windows + runs health checks)
.\start_services.ps1

# 4. In another terminal, start the frontend dev server
cd frontend
npm install
npm run dev
```

*(Note: When running Vite directly without Docker/Nginx, configure a proxy for `/api` to `http://127.0.0.1:8000` in `frontend/vite.config.js` so frontend API calls reach the gateway.)*

---

## Project Structure

```text
VoxAuditor/
├── docker-compose.yml          # Orchestrates all 6 containers, vox-net, and shared-data volume
├── backend.Dockerfile          # Python 3.11 image shared by all 5 FastAPI services
├── frontend.Dockerfile         # Multi-stage Node 22 build → Nginx Alpine image
├── Dockerfile.render           # Lightweight single-process image for 512 MB free-tier hosts
├── render.yaml                 # Render Blueprint for free auto-deploy from main
├── requirements.txt            # Slim Python deps (FastAPI, ChromaDB, ONNX Runtime, etc.)
├── start_services.ps1          # Windows PowerShell launcher with port cleanup & health checks
├── render/
│   └── app.py                  # Single-process FastAPI wrapper serving API + React SPA on $PORT
├── shared/
│   ├── database.py             # Enriches reviews.json & initializes indexed SQLite DB
│   └── reviews.json            # Seeded 230-review dataset across 3 appliance lines
├── scripts/
│   ├── data_generator.py       # Generates reproducible synthetic reviews with seasonal defects
│   └── test_qa.py              # Early standalone QA verification script
├── services/
│   ├── gateway/main.py         # Port 8000 — API Gateway + fan-out health checks
│   ├── review_store/main.py    # Port 8001 — Filtered & paginated SQLite review API
│   ├── vector_search/main.py   # Port 8002 — ChromaDB + all-MiniLM-L6-v2 semantic/temporal search
│   ├── analytics/main.py       # Port 8003 — SQL aggregations, MoM velocity & anomaly alerts
│   └── qa_agent/main.py        # Port 8004 — Query classification, entity extraction & RAG synthesis
└── frontend/
    ├── nginx.conf              # Serves SPA and reverse-proxies /api/ → http://gateway:8000
    ├── package.json            # React 19 + Vite 8 + Oxlint
    └── src/
        ├── App.jsx             # Top-level navigation across 4 views
        └── components/
            ├── Dashboard.jsx        # KPIs, custom SVG trend chart, alerts & intelligence table
            ├── ReviewExplorer.jsx   # Multi-facet filterable & paginated review explorer
            ├── AgentChat.jsx        # RAG chat UI with execution trace & citation sidebar
            └── ArchitectureView.jsx # System flow diagram & production scaling notes
```

---

## Engineering Highlights & Production Roadmap

**What this project demonstrates:**
- Clean separation of concerns across **5 independent FastAPI microservices** communicating strictly over HTTP (no cross-service Python imports).
- **Resource-aware container tuning** (single Gunicorn worker for the PyTorch embedding service vs. multi-worker I/O services).
- **100% local, privacy-preserving RAG** with verifiable citations and hard similarity thresholds to eliminate hallucinations.
- **Zero-chart-library frontend visualizations** using responsive, interactive SVG paths, grids, legends, and tooltips.

**Planned production enhancements:**
- Replace local SQLite/file-volume writes with PostgreSQL + managed vector storage (Qdrant / Weaviate / Pinecone) for horizontal scaling.
- Introduce **Apache Kafka** for real-time multi-channel review ingestion and **Redis** for caching pre-aggregated dashboard metrics.
- Implement full **comparative query mode** (currently routed to factual search) and optional local/hosted LLM synthesis on top of the same citation-verification layer.
- Add automated integration tests against the containerized microservices and GitHub Actions CI.

