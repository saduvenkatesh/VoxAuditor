"""
QA Agent Service — Port 8004
Hybrid retrieval pipeline: classifies queries, extracts filters, and calls the
Vector Search Service (port 8002) via HTTP — no direct Python imports.

This is the key microservices pattern: inter-service communication via REST.
"""
import json
import re
import os
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

os.environ["USE_TF"] = "0"
os.environ["TRANSFORMERS_NO_TF"] = "1"

# ── Inter-service URL & optional LLM config ──────────────────────────────────
VECTOR_SEARCH_URL = os.getenv("VECTOR_SEARCH_URL", "http://localhost:8002")
DEFAULT_GEMINI_MODEL = "gemini-flash-latest"
_RESOLVED_GEMINI_MODEL: Optional[str] = None


def _get_gemini_config() -> tuple[str, str]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    env_model = os.getenv("GEMINI_MODEL", "").strip()
    model = env_model or _RESOLVED_GEMINI_MODEL or DEFAULT_GEMINI_MODEL
    return api_key, model


async def _discover_flash_model(client: httpx.AsyncClient, api_key: str) -> Optional[str]:
    """Query Google's ListModels API to auto-pick an available generateContent Flash model."""
    global _RESOLVED_GEMINI_MODEL
    try:
        resp = await client.get(
            "https://generativelanguage.googleapis.com/v1beta/models",
            headers={"x-goog-api-key": api_key},
            timeout=10.0,
        )
        resp.raise_for_status()
        models = resp.json().get("models", [])
        candidates = []
        for m in models:
            name = m.get("name", "").removeprefix("models/")
            methods = m.get("supportedGenerationMethods", [])
            if "generateContent" in methods and "flash" in name.lower():
                if not any(skip in name.lower() for skip in ("image", "tts", "audio", "embedding", "live")):
                    candidates.append(name)
        if not candidates:
            for m in models:
                name = m.get("name", "").removeprefix("models/")
                if "generateContent" in m.get("supportedGenerationMethods", []) and "gemini" in name.lower():
                    candidates.append(name)
        if candidates:
            # Prefer non-lite, non-preview, latest sorted descending
            candidates.sort(key=lambda n: ("preview" in n or "exp" in n, "lite" in n, n), reverse=False)
            stable = [c for c in candidates if "preview" not in c and "exp" not in c and "lite" not in c]
            chosen = sorted(stable, reverse=True)[0] if stable else sorted(candidates, reverse=True)[0]
            _RESOLVED_GEMINI_MODEL = chosen
            return chosen
    except Exception:
        return None
    return None

# ── NLP helpers (mirrors qa_agent.py) ────────────────────────────────────────
STEM_MAPPING = {
    "melting": "melt", "melted": "melt", "melts": "melt",
    "burns": "burn", "burning": "burn", "burnt": "burn",
    "clicking": "click", "clicked": "click", "clicks": "click",
    "ticking": "tick", "ticks": "tick",
    "wobbles": "wobble", "wobbling": "wobble", "wobbled": "wobble",
    "shaking": "shake", "shakes": "shake",
    "grinding": "grind",
    "noises": "noise", "noisy": "noise", "noice": "noise",
    "rattles": "rattle", "rattling": "rattle",
    "smells": "smell", "smelled": "smell", "smelling": "smell",
    "odors": "odor", "odours": "odor",
    "filters": "filter", "filtr": "filter",
    "sensors": "sensor", "lights": "light",
}

TREND_KEYWORDS = [
    "over time", "getting worse", "getting better", "rising", "falling", "declining",
    "trend", "increasing", "decreasing", "month over month", "mom", "growing",
    "spike", "surge", "seasonal", "compare months", "historically", "trajectory",
    "improve", "improving", "deteriorating", "worsening", "pattern over",
]

COMPARATIVE_KEYWORDS = [
    "vs", "versus", "compare", "compared to", "which is better", "which is worse",
    "difference between", "between summer and winter",
]

PRIORITY_KEYWORDS = [
    "important", "priority", "prioritize", "prioritise", "urgent", "urgently",
    "asap", "critical", "severe", "worst", "top complaint", "top issue",
    "top problem", "biggest issue", "biggest problem", "biggest complaint",
    "resolve first", "resolved first", "fix first", "fixed first", "focus on",
    "resolve quickly", "resolved quickly", "quicly", "safety risk",
    "main complaint", "most serious", "most urgent", "most critical",
]

CATALOG_KEYWORDS = [
    "all products", "what products", "which products", "list products",
    "products available", "available products", "product catalog", "product list",
    "all models", "what models", "which models", "list models", "models available",
    "how many reviews", "total reviews", "how many products", "overview of products",
    "catalog", "product lines",
]

RECENT_KEYWORDS = [
    "latest review", "latest reviews", "newest review", "newest reviews",
    "recent review", "recent reviews", "most recent", "last review", "last reviews",
    "oldest review", "oldest reviews", "earliest review", "earliest reviews",
    "list latest", "show latest", "show recent", "list recent",
]

SAFETY_TERMS = {"fire", "hazard", "dangerous", "melt", "melted", "melting", "burn", "burnt", "burning", "smoke", "shock"}


def clean_and_stem(text: str) -> list:
    words = re.findall(r"\b\w+\b", text.lower())
    return [STEM_MAPPING.get(w, w) for w in words]


def classify_query(query: str) -> str:
    normalized = query.lower()
    for kw in CATALOG_KEYWORDS:
        if kw in normalized:
            return "catalog"
    for kw in RECENT_KEYWORDS:
        if kw in normalized:
            return "recent"
    for kw in TREND_KEYWORDS:
        if kw in normalized:
            return "trend"
    for kw in PRIORITY_KEYWORDS:
        if kw in normalized:
            return "priority"
    for kw in COMPARATIVE_KEYWORDS:
        if kw in normalized:
            return "comparative"
    return "factual"


def extract_entities_and_filters(query: str) -> dict:
    normalized = query.lower()
    product = None
    sentiment = None
    months = []

    # Product detection
    if any(kw in normalized for kw in ["heater", "heating", "calido", "solace"]):
        product = "Space Heater"
    elif any(kw in normalized for kw in ["fan", "florence", "stealth", "ceiling"]):
        product = "Ceiling Fan"
    elif any(kw in normalized for kw in ["purifier", "freshia", "meditate"]):
        product = "Air Purifier"

    # Sentiment
    if any(w in normalized for w in ["bad", "terrible", "poor", "worst", "unhappy", "angry", "mad", "broken", "fail", "complaint", "issue", "problem"]):
        sentiment = "negative"
    elif any(w in normalized for w in ["good", "great", "excellent", "praise", "happy", "love", "like", "best"]):
        sentiment = "positive"

    # Month detection
    month_names = {
        "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
        "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
        "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8,
        "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    }
    for mname, mnum in month_names.items():
        if re.search(r"\b" + mname + r"\b", normalized):
            months.append(mnum)
    if "winter" in normalized:
        months.extend([11, 12, 1, 2])
    elif "summer" in normalized:
        months.extend([4, 5, 6, 7, 8])

    # Keywords for context
    stopwords = {
        "why", "are", "what", "is", "the", "on", "in", "with", "about", "for",
        "to", "of", "and", "a", "an", "have", "has", "do", "does", "did", "get",
        "any", "how", "many", "there", "over", "time", "getting", "worse", "better",
        "trend", "rising", "falling",
    }
    product_keywords = {"heater", "fan", "purifier", "space", "ceiling", "air"}
    query_words = clean_and_stem(query)
    keywords = [w for w in query_words if w not in stopwords and w not in product_keywords and len(w) > 2]

    return {
        "product": product,
        "sentiment": sentiment,
        "months": list(set(months)),
        "keywords": keywords,
    }


# ── HTTP helpers (call Vector Search Service) ─────────────────────────────────
async def call_semantic_search(query: str, filters: dict = None, n_results: int = 20) -> list:
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{VECTOR_SEARCH_URL}/search/semantic",
            json={"query": query, "filters": filters, "n_results": n_results},
        )
        resp.raise_for_status()
        return resp.json()


async def call_temporal_trend_search(query: str, product: str = None, n_results: int = 60) -> dict:
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{VECTOR_SEARCH_URL}/search/temporal",
            json={"query": query, "product": product, "n_results": n_results},
        )
        resp.raise_for_status()
        return resp.json()


# ── Optional Gemini LLM Synthesis with Strict Citation Validation ────────────
async def _synthesize_with_gemini(
    query: str,
    reviews: list,
    query_type: str,
    steps: list,
    trend_summary: Optional[str] = None,
) -> Optional[dict]:
    """Synthesize a grounded answer with Gemini and validate every citation ID."""
    api_key, model = _get_gemini_config()
    if not api_key or not reviews:
        return None

    context_reviews = reviews[:12]
    evidence_lines = []
    for idx, r in enumerate(context_reviews, start=1):
        evidence_lines.append(
            f"[Review #{idx}] ({r['product']} | {r['model']} | {r['date']} | "
            f"{r['rating']}/5 | {r.get('category_tag', 'Unknown')}): \"{r['text']}\""
        )
    evidence_block = "\n".join(evidence_lines)

    trend_block = f"\nComputed monthly trend statistics:\n{trend_summary}\n" if trend_summary else ""
    system_instruction = (
        "You are Vox Auditor, a strictly grounded customer-review analyst. "
        "Answer ONLY using the numbered reviews provided. Never invent facts, policies, or counts. "
        "If the provided reviews do NOT directly answer the user's question "
        "(for example, the question asks about a defect, product, or policy not mentioned in the reviews), "
        "set answerable to false. "
        "If answerable is true, cite supporting reviews inline using exact [Review #N] tags "
        "and include every cited integer N in cited_numbers. "
        "Return JSON with keys: answerable (boolean), answer (string), cited_numbers (array of integers)."
    )
    user_prompt = (
        f"Query type: {query_type}\n"
        f"User question: {query}\n"
        f"{trend_block}\n"
        f"Retrieved reviews:\n{evidence_block}"
    )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "system_instruction": {"parts": [{"text": system_instruction}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.0,
            "responseMimeType": "application/json",
        },
    }

    steps.append(f"[LLM Synthesis] Calling Gemini ({model}) for grounded answer & answerability check...")
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                url,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
            )
            if resp.status_code == 404:
                discovered = await _discover_flash_model(client, api_key)
                if discovered and discovered != model:
                    model = discovered
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                    steps.append(f"[LLM Auto-Discover] Model returned 404; switching to available model '{model}'.")
                    resp = await client.post(
                        url,
                        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                        json=payload,
                    )
            resp.raise_for_status()
            body = resp.json()

        raw_text = body["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(raw_text)
    except httpx.HTTPStatusError as exc:
        steps.append(f"[LLM Fallback] Gemini returned HTTP {exc.response.status_code}; using deterministic template synthesis.")
        return None
    except Exception as exc:
        steps.append(f"[LLM Fallback] Gemini unavailable ({type(exc).__name__}); using deterministic template synthesis.")
        return None

    if not parsed.get("answerable", False):
        steps.append("[LLM Guardrail] Gemini determined retrieved reviews do not answer this question — refusing.")
        return {
            "answer": (
                "I do not know. The retrieved customer reviews do not contain direct evidence "
                "to answer this question. As a strict rule against hallucination, I cannot answer "
                "without supporting review evidence."
            ),
            "citations": [],
            "execution_steps": steps,
            "generation_mode": f"llm:{model}",
        }

    answer_text = str(parsed.get("answer", "")).strip()
    if not answer_text:
        steps.append("[LLM Fallback] Empty Gemini answer; using deterministic template synthesis.")
        return None

    # Post-generation citation validator: allow ONLY integers in 1..len(context_reviews)
    max_id = len(context_reviews)
    cited_from_field = [n for n in parsed.get("cited_numbers", []) if isinstance(n, int) and 1 <= n <= max_id]
    cited_from_text = [int(m) for m in re.findall(r"\[Review #(\d+)\]", answer_text) if 1 <= int(m) <= max_id]
    valid_nums = sorted(set(cited_from_field) | set(cited_from_text))

    if not valid_nums:
        steps.append("[LLM Guardrail] Response had zero valid citations — refusing to prevent hallucination.")
        return {
            "answer": (
                "I do not know. I could not verify supporting review citations for this answer. "
                "As a strict rule against hallucination, I cannot respond without verified evidence."
            ),
            "citations": [],
            "execution_steps": steps,
            "generation_mode": f"llm:{model}",
        }

    citations = []
    for num in valid_nums:
        r_copy = context_reviews[num - 1].copy()
        r_copy["citation_number"] = num
        citations.append(r_copy)

    steps.append(f"[Citation Validator] Verified {len(citations)} citation(s) against retrieved context.")
    return {
        "answer": answer_text,
        "citations": citations,
        "execution_steps": steps,
        "generation_mode": f"llm:{model}",
    }


# ── Response builders ─────────────────────────────────────────────────────────
async def _build_trend_response(query: str, filters: dict, steps: list) -> dict:
    steps.append("[Trend Mode] Calling vector-search service for temporal analysis...")

    trend_data = await call_temporal_trend_search(query, product=filters["product"], n_results=60)

    steps.append(f"[Trend Mode] Retrieved {trend_data['total_count']} semantically relevant reviews.")
    steps.append(f"[Trend Mode] Trend direction detected: {trend_data['direction'].upper()}")

    if trend_data["total_count"] == 0:
        steps.append("[Trend Mode] No matching reviews — aborting to prevent hallucination.")
        return {
            "answer": "I do not know. I could not find enough semantically relevant reviews to analyze "
                      "a trend for this topic. As a strict rule against hallucination, I cannot answer "
                      "without direct review evidence.",
            "citations": [],
            "execution_steps": steps,
        }

    prod_label = filters["product"] if filters["product"] else "all products"
    direction = trend_data["direction"]

    direction_emoji = {"rising": "📈", "declining": "📉", "stable": "➡️", "unknown": "❓"}
    direction_text = {
        "rising": "**increasing** over time",
        "declining": "**decreasing** over time",
        "stable": "**relatively stable**",
        "unknown": "unclear due to limited data",
    }

    # Optional Gemini LLM synthesis (with automatic template fallback)
    trend_summary = (
        f"Direction: {direction.upper()}, Total relevant reviews: {trend_data['total_count']}, "
        f"Monthly breakdown: "
        + ", ".join(f"{m['month']}={m['complaint_count']} complaints (avg {m['avg_rating']}/5)" for m in trend_data["monthly_data"])
    )
    llm_result = await _synthesize_with_gemini(query, trend_data["matched_reviews"], "trend", steps, trend_summary=trend_summary)
    if llm_result is not None:
        return llm_result

    answer_lines = [
        f"{direction_emoji.get(direction, '')} Based on semantic analysis of "
        f"**{trend_data['total_count']} relevant reviews** for **{prod_label}**, "
        f"this issue is {direction_text.get(direction, 'unknown')}."
    ]

    if trend_data["monthly_data"]:
        answer_lines.append("\n### Month-by-Month Breakdown:")
        for m in trend_data["monthly_data"]:
            bar = "█" * m["complaint_count"] + "░" * max(0, 5 - m["complaint_count"])
            answer_lines.append(
                f"- **{m['month']}**: {m['complaint_count']} complaints "
                f"(avg rating: {m['avg_rating']}/5) {bar}"
            )

    if direction == "rising":
        answer_lines.append(
            "\n⚠️ **Alert**: This issue shows an upward trend. The volume of complaints is "
            "increasing in recent months, suggesting the problem may be worsening."
        )
    elif direction == "declining":
        answer_lines.append(
            "\n✅ **Good news**: This issue appears to be declining. Fewer complaints are "
            "being reported in recent months."
        )
    else:
        answer_lines.append(
            "\nℹ️ The complaint volume for this issue is relatively consistent across months."
        )

    citations = []
    citation_id_map = {}
    for r in trend_data["matched_reviews"][:6]:
        cit_num = len(citation_id_map) + 1
        citation_id_map[r["review_id"]] = cit_num
        r_copy = r.copy()
        r_copy["citation_number"] = cit_num
        citations.append(r_copy)

    if citations:
        answer_lines.append("\n### Representative Reviews:")
        for c in citations:
            answer_lines.append(
                f"- [Review #{c['citation_number']}] ({c['date']}, {c['rating']}/5): "
                f"\"{c['text'][:100]}...\""
            )

    steps.append(f"Trend analysis complete. {len(citations)} citations attached.")
    return {"answer": "\n".join(answer_lines), "citations": citations, "execution_steps": steps}


async def _build_factual_response(query: str, filters: dict, steps: list, query_type: str = "factual") -> dict:
    steps.append("[Factual Mode] Calling vector-search service for semantic search...")

    search_filters = {}
    if filters["product"]:
        search_filters["product"] = filters["product"]
    if filters["sentiment"]:
        search_filters["sentiment"] = filters["sentiment"]
    if filters["months"]:
        search_filters["months"] = filters["months"]

    matched_reviews = await call_semantic_search(
        query, filters=search_filters if search_filters else None, n_results=20
    )

    steps.append(f"[Vector Search] Retrieved {len(matched_reviews)} semantically similar reviews.")

    if matched_reviews:
        top_score = matched_reviews[0]["similarity_score"]
        avg_score = sum(r["similarity_score"] for r in matched_reviews) / len(matched_reviews)
        steps.append(f"[Vector Search] Similarity — Top: {top_score:.3f}, Average: {avg_score:.3f}")
        matched_reviews = [r for r in matched_reviews if r["similarity_score"] >= 0.25]
        steps.append(f"[Vector Search] After threshold (>=0.25): {len(matched_reviews)} reviews remain.")

    if not matched_reviews:
        steps.append("No semantically relevant reviews found. Aborting to prevent hallucination.")
        feedback_msg = "I do not know. "
        if filters["product"]:
            feedback_msg += f"I could not find any semantically relevant reviews for '{filters['product']}' "
        else:
            feedback_msg += "I could not find any relevant reviews "
        feedback_msg += "matching your query. As a strict rule against hallucination, I cannot answer without direct review evidence."
        return {"answer": feedback_msg, "citations": [], "execution_steps": steps}

    # Optional Gemini LLM synthesis (with automatic template fallback)
    llm_result = await _synthesize_with_gemini(query, matched_reviews, query_type, steps)
    if llm_result is not None:
        return llm_result

    categories: dict = {}
    total_rating = 0
    praise_count = 0
    complaint_count = 0

    for r in matched_reviews:
        total_rating += r["rating"]
        cat = r.get("category_tag", "Other")
        if cat == "Praise" or r["rating"] >= 4:
            praise_count += 1
        else:
            complaint_count += 1
        if cat not in categories:
            categories[cat] = []
        categories[cat].append(r)

    avg_rating = round(total_rating / len(matched_reviews), 2)
    steps.append(f"Analysis: Avg Rating={avg_rating}, Praise={praise_count}, Complaints={complaint_count}")

    prod_label = filters["product"] if filters["product"] else "consumer products"
    answer_lines = [
        f"Based on **{len(matched_reviews)} semantically matched reviews** for **{prod_label}**, "
        f"the average rating is **{avg_rating}/5.0**."
    ]

    citations = []
    citation_id_map: dict = {}

    def get_citation_num(review_id: str) -> int:
        if review_id not in citation_id_map:
            citation_id_map[review_id] = len(citation_id_map) + 1
        return citation_id_map[review_id]

    complaint_categories = [c for c in categories if c not in ("Praise", "Other")]
    if complaint_categories:
        answer_lines.append("\n### Key Customer Issues Found:")
        for cat in sorted(complaint_categories):
            cat_reviews = categories[cat][:3]
            review_refs = []
            details_list = []
            for r in cat_reviews:
                num = get_citation_num(r["review_id"])
                citations.append(r)
                review_refs.append(f"[Review #{num}]")
                snippet = r.get("complaint_snippet", r["text"][:80])
                details_list.append(f'"{snippet}"')
            answer_lines.append(
                f"- **{cat}** (similarity: {cat_reviews[0]['similarity_score']:.2f}): "
                f"Customers report {' '.join(review_refs)}: {', '.join(details_list)}."
            )

    if "Praise" in categories and filters["sentiment"] != "negative":
        answer_lines.append("\n### Customer Praise & Positive Feedback:")
        for r in categories["Praise"][:3]:
            num = get_citation_num(r["review_id"])
            citations.append(r)
            sentences = re.split(r"[.!?]+", r["text"])
            snippet = sentences[0].strip() if sentences else r["text"][:60]
            answer_lines.append(f"- [Review #{num}]: \"{snippet}\"")

    # De-duplicate and sort citations
    unique_citations = []
    seen_ids: set = set()
    for c in citations:
        if c["review_id"] not in seen_ids:
            seen_ids.add(c["review_id"])
            c_copy = c.copy()
            c_copy["citation_number"] = citation_id_map[c["review_id"]]
            unique_citations.append(c_copy)
    unique_citations.sort(key=lambda x: x["citation_number"])

    steps.append("Response synthesized with vector-retrieved citations.")
    return {"answer": "\n".join(answer_lines), "citations": unique_citations, "execution_steps": steps}


async def _build_priority_response(query: str, filters: dict, steps: list) -> dict:
    """Rank critical complaints by safety risk, severity (low rating), and volume."""
    steps.append("[Priority Mode] Broad urgency/priority question detected — retrieving critical defects across categories...")

    search_filters = {"sentiment": "negative"}
    if filters["product"]:
        search_filters["product"] = filters["product"]

    safety_batch = await call_semantic_search(
        "dangerous fire hazard switch melted burnt burning defect failure",
        filters=search_filters,
        n_results=60,
    )
    general_batch = await call_semantic_search(
        "loud noise grinding wobbling vibration chemical odor smell sensor bug broken",
        filters=search_filters,
        n_results=60,
    )

    by_id: dict = {}
    for r in safety_batch + general_batch:
        by_id[r["review_id"]] = r
    all_neg = list(by_id.values())
    steps.append(f"[Priority Mode] Collected {len(all_neg)} unique negative reviews across defect categories.")

    if not all_neg:
        return {
            "answer": "I do not know. No negative customer reviews were found matching your scope.",
            "citations": [],
            "execution_steps": steps,
        }

    # Aggregate severity metrics per complaint category
    cat_buckets: dict = {}
    for r in all_neg:
        cat = r.get("category_tag", "Other Complaints")
        if cat in ("Praise", "Other Complaints"):
            continue
        cat_buckets.setdefault(cat, []).append(r)

    ranked = []
    for cat, items in cat_buckets.items():
        total = len(items)
        avg_rt = round(sum(x["rating"] for x in items) / total, 2)
        critical_cnt = sum(1 for x in items if x["rating"] <= 2)
        safety_hits = sum(
            1 for x in items
            if any(term in x["text"].lower() for term in SAFETY_TERMS)
        )
        ranked.append({
            "category": cat,
            "product": items[0]["product"],
            "total": total,
            "critical_cnt": critical_cnt,
            "avg_rating": avg_rt,
            "safety_hits": safety_hits,
            "items": sorted(items, key=lambda x: (x["rating"], -x.get("similarity_score", 0))),
        })

    ranked.sort(key=lambda c: (c["safety_hits"] > 0, c["safety_hits"], -c["avg_rating"], c["critical_cnt"]), reverse=True)
    steps.append(
        "[Priority Mode] Top ranked defect: "
        + (f"{ranked[0]['category']} ({ranked[0]['product']}, avg {ranked[0]['avg_rating']}/5, {ranked[0]['safety_hits']} safety hits)" if ranked else "none")
    )

    # Pick balanced representative critical reviews (up to 12 for Gemini context)
    representative = []
    for group in ranked[:4]:
        representative.extend(group["items"][:3])
    representative = representative[:12]

    priority_summary = "Ranked defect severity across negative reviews:\n" + "\n".join(
        f"{idx}. {c['category']} ({c['product']}): {c['total']} retrieved complaints, "
        f"{c['critical_cnt']} critical (1-2★), avg rating {c['avg_rating']}/5, "
        f"safety-keyword hits: {c['safety_hits']}"
        for idx, c in enumerate(ranked, start=1)
    )

    llm_result = await _synthesize_with_gemini(
        query, representative, "priority", steps, trend_summary=priority_summary
    )
    if llm_result is not None:
        return llm_result

    # Deterministic fallback when LLM is unavailable
    lines = ["### Highest-Priority Complaints to Resolve First:"]
    citations = []
    cit_num = 1
    for idx, c in enumerate(ranked[:3], start=1):
        top_rev = c["items"][0]
        r_copy = top_rev.copy()
        r_copy["citation_number"] = cit_num
        citations.append(r_copy)
        safety_note = f", **{c['safety_hits']} safety/fire-hazard reports**" if c["safety_hits"] > 0 else ""
        lines.append(
            f"{idx}. **{c['category']} ({c['product']})** — Avg rating **{c['avg_rating']}/5**, "
            f"{c['critical_cnt']} critical (1–2★) of {c['total']} complaints{safety_note}. "
            f"Example [Review #{cit_num}]: \"{top_rev['text'][:110]}\""
        )
        cit_num += 1

    steps.append("[Priority Mode] Deterministic severity ranking complete.")
    return {"answer": "\n".join(lines), "citations": citations, "execution_steps": steps}


async def _build_catalog_response(query: str, steps: list) -> dict:
    """Answer catalog/count questions directly from SQLite instead of vector search."""
    import sqlite3
    from collections import defaultdict

    db_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "shared", "reviews.db"))
    steps.append("[Catalog Mode] Structured SQL query against reviews.db (exact counts, not vector search).")
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT product, model, COUNT(*) as count, ROUND(AVG(rating), 2) as avg_rating
            FROM reviews
            GROUP BY product, model
            ORDER BY product, count DESC
            """
        ).fetchall()
        total_row = conn.execute(
            "SELECT COUNT(*) as total, ROUND(AVG(rating), 2) as avg_rating, MIN(date) as min_d, MAX(date) as max_d FROM reviews"
        ).fetchone()
        conn.close()
    except Exception as exc:
        steps.append(f"[Catalog Mode] SQLite error: {type(exc).__name__}")
        return {
            "answer": "I could not read the product catalog from the database.",
            "citations": [],
            "execution_steps": steps,
        }

    grouped: dict = defaultdict(list)
    for r in rows:
        grouped[r["product"]].append(dict(r))

    lines = [
        f"There are **{len(grouped)} product lines** and **{len(rows)} models** across "
        f"**{total_row['total']} reviews** (avg rating **{total_row['avg_rating']}/5.0**, "
        f"{total_row['min_d']} to {total_row['max_d']}):"
    ]
    for product in sorted(grouped.keys()):
        models = grouped[product]
        prod_total = sum(m["count"] for m in models)
        lines.append(f"\n### {product} ({prod_total} reviews)")
        for m in models:
            lines.append(f"- **{m['model']}** — {m['count']} reviews (avg rating: {m['avg_rating']}/5)")

    steps.append(f"[Catalog Mode] Returned {len(grouped)} product lines, {len(rows)} models, {total_row['total']} total reviews.")
    return {"answer": "\n".join(lines), "citations": [], "execution_steps": steps, "generation_mode": "sql-catalog"}


async def _build_recent_response(query: str, filters: dict, steps: list) -> dict:
    """Answer latest/recent/oldest review queries directly via SQL ORDER BY date."""
    import sqlite3

    db_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "shared", "reviews.db"))
    normalized = query.lower()
    ascending = any(kw in normalized for kw in ("oldest", "earliest", "first review"))
    order_dir = "ASC" if ascending else "DESC"
    label = "Oldest" if ascending else "Latest"

    # Optional explicit count like "latest 5 reviews"
    num_match = re.search(r"\b(\d{1,2})\b", normalized)
    limit = max(1, min(int(num_match.group(1)), 20)) if num_match else 8

    sql = "SELECT * FROM reviews WHERE 1=1"
    params: list = []
    if filters["product"]:
        sql += " AND product = ?"
        params.append(filters["product"])
    if filters["sentiment"] == "negative":
        sql += " AND rating <= 3"
    elif filters["sentiment"] == "positive":
        sql += " AND rating >= 4"
    sql += f" ORDER BY date {order_dir}, review_id {order_dir} LIMIT ?"
    params.append(limit)

    steps.append(f"[Recent Mode] Structured SQL query: ORDER BY date {order_dir} LIMIT {limit}.")
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        conn.close()
    except Exception as exc:
        steps.append(f"[Recent Mode] SQLite error: {type(exc).__name__}")
        return {"answer": "I could not read reviews from the database.", "citations": [], "execution_steps": steps}

    if not rows:
        return {"answer": "No reviews matched your filter criteria.", "citations": [], "execution_steps": steps}

    scope = f" for **{filters['product']}**" if filters["product"] else ""
    lines = [f"### {label} {len(rows)} Reviews{scope}:"]
    citations = []
    for idx, r in enumerate(rows, start=1):
        r_copy = r.copy()
        r_copy["citation_number"] = idx
        citations.append(r_copy)
        lines.append(
            f"- [Review #{idx}] **{r['date']}** • {r['product']} ({r['model']}) • "
            f"**{r['rating']}/5** • _{r.get('category_tag', 'Unknown')}_: \"{r['text'][:120]}\""
        )

    steps.append(f"[Recent Mode] Returned {len(citations)} reviews ordered by date {order_dir}.")
    return {"answer": "\n".join(lines), "citations": citations, "execution_steps": steps, "generation_mode": "sql-recent"}


async def answer_question(query: str) -> dict:
    """Main orchestration — classify, extract, route, respond."""
    steps = [f"Received query: '{query}'"]

    query_type = classify_query(query)
    steps.append(f"[Query Classification] Type: {query_type.upper()}")

    if query_type == "catalog":
        return await _build_catalog_response(query, steps)

    filters = extract_entities_and_filters(query)
    steps.append(
        f"Parsed constraints: product={filters['product']}, sentiment={filters['sentiment']}, "
        f"months={filters['months']}, keywords={filters['keywords']}"
    )

    if query_type == "recent":
        return await _build_recent_response(query, filters, steps)
    if query_type == "trend":
        return await _build_trend_response(query, filters, steps)
    if query_type == "priority":
        return await _build_priority_response(query, filters, steps)
    return await _build_factual_response(query, filters, steps, query_type=query_type)


# ── App ───────────────────────────────────────────────────────────────────────
app = FastAPI(title="QA Agent Service", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class QARequest(BaseModel):
    query: str


@app.get("/health")
async def health():
    # Verify vector-search is reachable
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"{VECTOR_SEARCH_URL}/health")
            vs_status = resp.json().get("status", "unknown")
    except Exception:
        vs_status = "unreachable"
    api_key, model = _get_gemini_config()
    return {
        "status": "ok",
        "service": "qa-agent",
        "vector_search_dependency": vs_status,
        "llm_enabled": bool(api_key),
        "llm_model": model if api_key else None,
    }


@app.post("/qa")
async def post_qa(req: QARequest):
    """Answer a natural language question using RAG over the review corpus."""
    try:
        result = await answer_question(req.query)
        return result
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Vector Search Service error: {exc}")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8004, reload=False)
