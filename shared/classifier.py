"""
Production-ready hybrid review classification module (zero external ML deps).

Supports three techniques:
1. Zero-shot embedding classification (ChromaDB ONNX all-MiniLM-L6-v2 cosine similarity
   against natural-language category prototypes).
2. Online cosine centroid clustering (BIRCH-style micro-clustering in pure NumPy)
   to discover emerging/unknown defect categories from "Other Complaints".
3. Optional Gemini structured tagging to name newly discovered clusters or classify
   ambiguous reviews when GEMINI_API_KEY is configured.
"""
import json
import os
import re
from collections import Counter
from typing import Optional

import numpy as np

# Natural-language prototypes for zero-shot cosine classification
CATEGORY_PROTOTYPES = {
    "Switch Melting": (
        "Power switch button or toggle overheated, got extremely hot, burnt, melted, "
        "fused, smelled like burning plastic, or became a fire hazard."
    ),
    "Blower Grinding Noise": (
        "Heater blower fan makes loud grinding, rattling, squeaking, or vibrating "
        "mechanical noise like something is loose inside."
    ),
    "Clicking Sound": (
        "Ceiling fan motor or canopy makes an annoying rhythmic clicking, ticking, "
        "or tick-tock sound while running at medium or low speed."
    ),
    "Wobbling Regulator": (
        "Ceiling fan wobbles, shakes, vibrates excessively at high speed, has an "
        "unstable mounting rod, or creaks from the ceiling."
    ),
    "Filter Light Bug": (
        "Air purifier red filter replacement indicator light stays stuck on, "
        "won't turn off or reset even after installing a new filter, sensor bug."
    ),
    "Chemical Odor": (
        "Air purifier emits a strange chemical, plastic, glue, or ozone smell/odor "
        "from the new filter that makes eyes water."
    ),
}

PRAISE_PROTOTYPE = (
    "Happy satisfied customer praising the product: works great, silent motor, "
    "heats quickly, clears smoke and cooking odors effortlessly, stylish design, "
    "good build quality, energy saving, worth the money, highly recommended."
)

ZERO_SHOT_THRESHOLD = float(os.getenv("ZERO_SHOT_THRESHOLD", "0.32"))
MIXED_REVIEW_THRESHOLD = float(os.getenv("MIXED_REVIEW_THRESHOLD", "0.60"))
CLUSTER_SIM_THRESHOLD = float(os.getenv("CLUSTER_SIM_THRESHOLD", "0.52"))

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "have", "has", "was",
    "were", "are", "but", "not", "very", "after", "when", "just", "like", "into",
    "about", "all", "too", "out", "can", "will", "had", "been", "also", "some",
    "there", "their", "what", "which", "would", "could", "should", "product",
    "review", "money", "waste", "buying", "mistake", "honestly", "actually",
    "usually", "don", "write", "reviews", "good", "bad", "even", "still",
    "really", "makes", "make", "made", "days", "weeks", "month", "time",
}

_embedding_fn = None


def _get_embedding_fn():
    global _embedding_fn
    if _embedding_fn is None:
        from chromadb.utils.embedding_functions import DefaultEmbeddingFunction
        _embedding_fn = DefaultEmbeddingFunction()
    return _embedding_fn


def _normalize(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms = np.where(norms == 0, 1.0, norms)
    return matrix / norms


def embed_texts(texts: list[str]) -> np.ndarray:
    if not texts:
        return np.zeros((0, 384), dtype=np.float32)
    raw = _get_embedding_fn()(texts)
    arr = np.asarray(raw, dtype=np.float32)
    return _normalize(arr)


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"[.!?]+", text) if len(s.strip()) > 3]


def _best_sentence_snippet(sentences: list[str], proto_vec: np.ndarray) -> str:
    if not sentences:
        return ""
    if len(sentences) == 1:
        return sentences[0]
    sent_vecs = embed_texts(sentences)
    sims = sent_vecs @ proto_vec
    return sentences[int(np.argmax(sims))]


def classify_reviews_zero_shot(
    reviews: list[dict],
    threshold: float = ZERO_SHOT_THRESHOLD,
    mixed_threshold: float = MIXED_REVIEW_THRESHOLD,
) -> list[dict]:
    """Classify a batch of reviews via zero-shot cosine similarity to prototypes."""
    if not reviews:
        return reviews

    tags = list(CATEGORY_PROTOTYPES.keys())
    proto_texts = [CATEGORY_PROTOTYPES[t] for t in tags] + [PRAISE_PROTOTYPE]
    all_proto_vecs = embed_texts(proto_texts)  # (K+1, 384)
    proto_vecs = all_proto_vecs[:-1]  # (K, 384)
    praise_vec = all_proto_vecs[-1]   # (384,)

    review_texts = [f"{r.get('product', '')} review: {r['text']}" for r in reviews]
    rev_vecs = embed_texts(review_texts)  # (N, 384)
    sim_matrix = rev_vecs @ proto_vecs.T  # (N, K)
    praise_sims = rev_vecs @ praise_vec   # (N,)

    # First pass: assign categories & collect sentences needing snippet extraction
    pending_sentences: list[str] = []
    pending_map: list[tuple[int, int, int, int]] = []  # (review_idx, proto_idx, start, end)

    for i, r in enumerate(reviews):
        sims = sim_matrix[i]
        best_idx = int(np.argmax(sims))
        best_tag = tags[best_idx]
        best_score = float(sims[best_idx])
        praise_score = float(praise_sims[i])
        is_praise = r["rating"] >= 4

        # Contrastive decision: complaint must clear threshold AND beat praise for high ratings
        is_complaint_match = (
            (not is_praise and best_score >= threshold)
            or (is_praise and best_score >= mixed_threshold and best_score > praise_score + 0.08)
        )
        if is_complaint_match:
            r["category_tag"] = best_tag
            r["confidence"] = round(best_score, 4)
            r["classification_method"] = "zero-shot-onnx"
            sents = split_sentences(r["text"])
            if len(sents) == 1:
                r["complaint_snippet"] = sents[0]
            elif len(sents) > 1:
                start = len(pending_sentences)
                pending_sentences.extend(sents)
                pending_map.append((i, best_idx, start, len(pending_sentences)))
            else:
                r["complaint_snippet"] = r["text"][:80]
        elif is_praise:
            r["category_tag"] = "Praise"
            r["confidence"] = round(1.0 - best_score, 4)
            r["classification_method"] = "rating+zero-shot"
            r["complaint_snippet"] = ""
        else:
            r["category_tag"] = "Other Complaints"
            r["confidence"] = round(best_score, 4)
            r["classification_method"] = "unmatched-for-clustering"
            r["complaint_snippet"] = r["text"][:60] + ("..." if len(r["text"]) > 60 else "")

    # Second pass: ONE batched ONNX call for all snippet sentences
    if pending_sentences:
        all_sent_vecs = embed_texts(pending_sentences)
        for rev_idx, proto_idx, start, end in pending_map:
            sims = all_sent_vecs[start:end] @ proto_vecs[proto_idx]
            reviews[rev_idx]["complaint_snippet"] = pending_sentences[start + int(np.argmax(sims))]

    return reviews


def _top_cluster_terms(texts: list[str], top_k: int = 3) -> list[str]:
    counts: Counter = Counter()
    for t in texts:
        words = re.findall(r"\b[a-z]{4,}\b", t.lower())
        for w in words:
            if w not in _STOPWORDS:
                counts[w] += 1
    return [w for w, _ in counts.most_common(top_k)]


def _label_cluster_with_gemini(sample_texts: list[str]) -> Optional[str]:
    """Optional Gemini labeling for newly discovered defect clusters."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    import httpx
    bullets = "\n".join(f"- {t[:200]}" for t in sample_texts[:6])
    payload = {
        "contents": [{
            "role": "user",
            "parts": [{
                "text": (
                    "Give a concise 2-4 word product defect label for this cluster of customer complaints. "
                    "Return JSON: {\"label\": \"...\"}.\n\n" + bullets
                )
            }]
        }],
        "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
    }
    try:
        resp = httpx.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json=payload,
            timeout=15.0,
        )
        resp.raise_for_status()
        raw = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        label = str(json.loads(raw).get("label", "")).strip()
        return label or None
    except Exception:
        return None


def discover_new_clusters(
    reviews: list[dict],
    sim_threshold: float = CLUSTER_SIM_THRESHOLD,
    min_cluster_size: int = 2,
) -> list[dict]:
    """
    Lightweight online cosine centroid clustering (BIRCH-style micro-clustering).
    Groups unmatched negative reviews to surface emerging/unknown defect categories.
    """
    candidates = [
        r for r in reviews
        if r.get("rating", 5) <= 3 and r.get("category_tag") in ("Other Complaints", None, "")
    ]
    if not candidates:
        return []

    vecs = embed_texts([r["text"] for r in candidates])
    centroids: list[np.ndarray] = []
    members: list[list[int]] = []

    for idx, vec in enumerate(vecs):
        if not centroids:
            centroids.append(vec.copy())
            members.append([idx])
            continue
        sims = np.asarray(centroids) @ vec
        best_c = int(np.argmax(sims))
        if float(sims[best_c]) >= sim_threshold:
            members[best_c].append(idx)
            # Online centroid update (streaming)
            c_vecs = vecs[members[best_c]]
            mean_vec = c_vecs.mean(axis=0)
            norm = np.linalg.norm(mean_vec)
            centroids[best_c] = mean_vec / (norm if norm > 0 else 1.0)
        else:
            centroids.append(vec.copy())
            members.append([idx])

    discovered = []
    for c_idx, idxs in enumerate(members):
        if len(idxs) < min_cluster_size:
            continue
        c_reviews = [candidates[i] for i in idxs]
        texts = [r["text"] for r in c_reviews]
        terms = _top_cluster_terms(texts)
        llm_label = _label_cluster_with_gemini(texts)
        label = llm_label or (" ".join(t.title() for t in terms[:2]) + " Issue" if terms else f"Emerging Cluster #{c_idx + 1}")
        discovered.append({
            "cluster_id": f"CLUSTER-{c_idx + 1}",
            "suggested_label": label,
            "labeled_by": "gemini" if llm_label else "keyword-centroid",
            "count": len(c_reviews),
            "avg_rating": round(sum(r["rating"] for r in c_reviews) / len(c_reviews), 2),
            "top_terms": terms,
            "review_ids": [r["review_id"] for r in c_reviews],
            "sample_texts": [r["text"][:140] for r in c_reviews[:3]],
        })

    discovered.sort(key=lambda c: (c["count"], -c["avg_rating"]), reverse=True)
    return discovered
