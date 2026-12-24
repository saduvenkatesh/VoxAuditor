"""
Lightweight single-process entrypoint for free-tier cloud hosts (512 MB RAM).
Reuses the exact service modules from services/ without duplicating logic,
and serves the built React 19 frontend on the same port.
"""
import importlib.util
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(os.getenv("STATIC_DIR", str(ROOT / "frontend" / "dist")))


def _load_service(name: str, rel_path: str):
    path = ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


review_store = _load_service("vox_review_store", "services/review_store/main.py")
vector_search = _load_service("vox_vector_search", "services/vector_search/main.py")
analytics = _load_service("vox_analytics", "services/analytics/main.py")
qa_agent = _load_service("vox_qa_agent", "services/qa_agent/main.py")


# Route QA agent retrieval directly in-process to avoid multi-process RAM overhead
async def _inproc_semantic(query: str, filters: dict = None, n_results: int = 20) -> list:
    return vector_search.do_semantic_search(query, filters, n_results)


async def _inproc_temporal(query: str, product: str = None, n_results: int = 60) -> dict:
    return vector_search.do_temporal_trend_search(query, product, n_results)


qa_agent.call_semantic_search = _inproc_semantic
qa_agent.call_temporal_trend_search = _inproc_temporal


@asynccontextmanager
async def lifespan(app: FastAPI):
    db_path = ROOT / "shared" / "reviews.db"
    if not db_path.exists():
        import shared.database as db_mod
        db_mod.setup_database()
    vector_search.ensure_index()
    yield


app = FastAPI(title="Vox Auditor", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class QARequest(BaseModel):
    query: str


@app.get("/health")
def health():
    rs = review_store.health()
    vs = vector_search.health()
    an = analytics.health()
    api_key, model = qa_agent._get_gemini_config()
    qa = {
        "status": "ok" if vs.get("status") == "ok" else "degraded",
        "service": "qa-agent",
        "vector_search_dependency": vs.get("status"),
        "llm_enabled": bool(api_key),
        "llm_model": model if api_key else None,
    }
    results = {"review-store": rs, "vector-search": vs, "analytics": an, "qa-agent": qa}
    all_ok = all(r.get("status") == "ok" for r in results.values())
    return {"status": "ok" if all_ok else "degraded", "mode": "single-process-onnx", "services": results}


@app.get("/api/dashboard")
def get_dashboard():
    return analytics.get_dashboard_summary()


@app.get("/api/classify/info")
def get_classify_info():
    return analytics.get_classification_info()


@app.get("/api/classify/discover")
def get_classify_discover():
    return analytics.get_discovered_clusters()


@app.get("/api/reviews")
def get_reviews(
    product: Optional[str] = None,
    rating: Optional[str] = None,
    category_tag: Optional[str] = None,
    search: Optional[str] = None,
    page: int = Query(1, ge=1),
    limit: int = Query(10, ge=1),
):
    return review_store.get_reviews(
        product=product,
        rating=rating,
        category_tag=category_tag,
        search=search,
        page=page,
        limit=limit,
    )


@app.post("/api/qa")
async def post_qa(req: QARequest):
    return await qa_agent.answer_question(req.query)


@app.get("/api/index-status")
def index_status():
    return vector_search._get_index_status_data()


@app.post("/api/reindex")
def reindex():
    success = vector_search.build_index()
    return {"success": success, **vector_search._get_index_status_data()}


# Serve static React 19 SPA build
if STATIC_DIR.exists():
    assets_dir = STATIC_DIR / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        base = STATIC_DIR.resolve()
        candidate = (base / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(base):
            return FileResponse(str(candidate))
        return FileResponse(str(base / "index.html"))
