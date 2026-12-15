"""Small, reproducible preference model trained on explicit human decisions only."""

import hashlib
import base64
import binascii
import json
import math
import os
import re
import sqlite3
import unicodedata
from functools import lru_cache
from pathlib import Path

FIRST_EDITION = "2026-10-23"
MODEL_VERSION = 2
BUCKETS = 256
SEMANTIC_VECTOR_PREFIX = "semantic_"


def _tokens(text):
    folded = unicodedata.normalize("NFKD", str(text or "").lower())
    return re.findall(r"[a-z0-9]{3,}", "".join(c for c in folded if not unicodedata.combining(c)))


def _article_identity(option):
    """Return the same URL/date identity used by the persisted E5 index.

    Historical review options often contain an Arquivo.pt replay URL. The
    semantic index stores the original article URL, so unwrap that replay
    prefix before deriving the key. This function never performs network I/O.
    """
    url = (option.get("canonical_url") or option.get("article_url") or
           option.get("source_url") or option.get("url") or "")
    replay = re.match(
        r"https?://arquivo\.pt/(?:wayback|noFrame/replay)/\d{8,14}/(https?://.+)$",
        str(url), flags=re.IGNORECASE,
    )
    if replay:
        url = replay.group(1)
    published = str(option.get("source_news_date") or option.get("source_published_at") or "")[:10]
    if not url or len(published) != 10:
        return None
    try:
        from archive_news_index import canonical_article_url
        from archive_semantic_index import _semantic_key

        return _semantic_key(canonical_article_url(url), published)
    except Exception:
        return None


def _semantic_database_path():
    configured = os.environ.get("ARQUIVO_NEWS_METADATA_DB")
    if configured:
        return Path(configured)
    root = Path(os.environ.get("ARQUIVO_CDXJ_DIR", "arquivo_cdxj"))
    return root / "archive_news_metadata.sqlite"


@lru_cache(maxsize=2048)
def _read_local_semantic_vector(database_path, semantic_key):
    """Read one quantised E5 vector from the local metadata cache only."""
    path = Path(database_path)
    if not semantic_key or not path.is_file():
        return None
    try:
        from archive_semantic_rank import _vector
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            row = db.execute(
                "SELECT vector FROM article_embeddings WHERE semantic_key=?",
                (semantic_key,),
            ).fetchone()
        finally:
            db.close()
        vector = _vector(row[0]) if row else None
        if vector is None:
            return None
        return tuple(float(value) for value in vector.tolist())
    except (OSError, sqlite3.Error, ImportError, TypeError, ValueError):
        return None


def _semantic_vector(option):
    """Get a vector supplied by the caller or persisted locally.

    No remote dataset lookup and no model download happen in this path. Daily
    selection therefore remains bounded and falls back to lexical features when
    the progressive semantic index is not present on the runner.
    """
    supplied = option.get("_semantic_vector") or option.get("semantic_vector")
    if isinstance(supplied, (list, tuple)) and supplied:
        try:
            values = [float(value) for value in supplied]
            norm = math.sqrt(sum(value * value for value in values))
            if norm > 1e-8:
                return tuple(value / norm for value in values)
        except (TypeError, ValueError):
            pass
    payload = option.get("semantic_vector_b64")
    if isinstance(payload, str) and payload:
        try:
            encoding = option.get("semantic_vector_encoding", "int8-base64-v1")
            if encoding != "int8-base64-v1":
                raise ValueError("unsupported semantic vector encoding")
            supplied_model = str(option.get("semantic_vector_model") or "")
            if supplied_model:
                try:
                    from archive_semantic_index import MODEL_VERSION as current_model
                except Exception:
                    current_model = ""
                if current_model and supplied_model != str(current_model):
                    raise ValueError("stale semantic vector model")
            raw = base64.b64decode(payload.encode("ascii"), validate=True)
            dimension = int(option.get("semantic_vector_dim") or len(raw))
            if dimension != len(raw) or not 1 <= dimension <= 512:
                raise ValueError("invalid semantic vector dimension")
            values = [value if value < 128 else value - 256 for value in raw]
            norm = math.sqrt(sum(value * value for value in values))
            if norm > 1e-8:
                return tuple(value / norm for value in values)
        except (ValueError, TypeError, binascii.Error, UnicodeEncodeError):
            pass
    key = _article_identity(option)
    if not key:
        return None
    return _read_local_semantic_vector(str(_semantic_database_path()), key)


def semantic_features(option):
    """Return bounded, deterministic features from an E5 vector, if present."""
    vector = _semantic_vector(option)
    if not vector:
        return {}
    return {f"{SEMANTIC_VECTOR_PREFIX}{index}": round(value, 6)
            for index, value in enumerate(vector)}


def features(option):
    """Combine stable lexical features with an optional local E5 vector."""
    words = _tokens(option.get("title")) + _tokens(option.get("summary"))[:35]
    words += ["category_" + "_".join(_tokens(option.get("category"))),
              "scope_" + str(option.get("audience_scope") or "unknown")]
    result = {}
    for word in sorted(set(words)):
        bucket = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=4).digest(), "big") % BUCKETS
        result[str(bucket)] = 1.0
    result["bias"] = 1.0
    result.update(semantic_features(option))
    return result


def _valid_reason(value):
    return isinstance(value, str) and 2 <= len(value.strip()) <= 500


def examples_from_posts(posts):
    """Unselected options and automatic approvals never become negative examples."""
    examples = []
    seen = set()
    for post in posts:
        if not isinstance(post, dict) or post.get("lang", "pt") != "pt":
            continue
        if str(post.get("date", "")) < FIRST_EDITION:
            continue
        options = post.get("options") or []
        if (post.get("human_choice_confirmed") is True
                and post.get("approval_source") != "automatic"
                and post.get("status") in ("approved", "published")):
            try:
                index = int(post.get("selected_option", 0))
                option = options[index] if 0 <= index < len(options) else None
            except (TypeError, ValueError):
                option = None
            if isinstance(option, dict) and option.get("title"):
                key = (post.get("id"), "positive")
                if key not in seen:
                    examples.append((option, 1))
                    seen.add(key)
        for event in post.get("review_events") or []:
            if (not isinstance(event, dict) or event.get("actor") != "human"
                    or event.get("action") != "option_rejected" or not _valid_reason(event.get("reason"))):
                continue
            option = event.get("rejected_option") or {}
            if not isinstance(option, dict) or not option.get("title"):
                continue
            index = option.get("option_index")
            if type(index) is int and 0 <= index < len(options) and isinstance(options[index], dict):
                candidate = options[index]
                if candidate.get("article_url") == option.get("article_url") and candidate.get("title") == option.get("title"):
                    option = candidate
            key = (post.get("id"), "negative", option.get("article_url") or option["title"])
            if key not in seen:
                examples.append((option, 0))
                seen.add(key)
    return examples


def train(posts):
    """Regularized logistic regression. Require evidence of both decisions to rank."""
    examples = examples_from_posts(posts)
    positives = sum(label for _, label in examples)
    negatives = len(examples) - positives
    pairs = []
    event_counts = {}
    event_kinds = {"content": {}, "presentation": {}, "workflow": {}}
    for post in posts:
        if not isinstance(post, dict) or str(post.get("date", "")) < FIRST_EDITION:
            continue
        for event in post.get("review_events") or []:
            if isinstance(event, dict) and event.get("actor") == "human":
                action = str(event.get("action") or "unknown")
                event_counts[action] = event_counts.get(action, 0) + 1
                if action in {"option_selected", "option_rejected"}:
                    kind = "content"
                elif action in {"title_edited", "image_changed", "image_replaced", "caption_edited"}:
                    kind = "presentation"
                else:
                    kind = "workflow"
                event_kinds[kind][action] = event_kinds[kind].get(action, 0) + 1
        if (post.get("lang", "pt") != "pt" or post.get("human_choice_confirmed") is not True
                or post.get("approval_source") == "automatic" or post.get("status") not in ("approved", "published")):
            continue
        # A deliberate selection provides a relative comparison within that review.
        # Unselected alternatives remain unlabeled in the binary training set.
        options = post.get("options") or []
        index = post.get("selected_option")
        selected_events = [e for e in post.get("review_events") or [] if isinstance(e, dict)
                           and e.get("actor") == "human" and e.get("action") == "option_selected"
                           and e.get("selected_option") == index]
        if type(index) is int and 0 <= index < len(options) and selected_events:
            chosen = options[index]
            if isinstance(chosen, dict) and chosen.get("title"):
                pairs.extend((chosen, other) for i, other in enumerate(options)
                             if i != index and isinstance(other, dict) and other.get("title"))
    weights = {}
    if positives and (negatives or pairs):
        prepared = [(features(option), label) for option, label in examples]
        comparisons = [(features(chosen), features(other)) for chosen, other in pairs]
        for epoch in range(40):
            rate = 0.06 / (1 + epoch * 0.05)
            for vector, label in prepared:
                z = sum(weights.get(key, 0.0) * value for key, value in vector.items())
                prediction = 1 / (1 + math.exp(-max(-30, min(30, z))))
                for key, value in vector.items():
                    weights[key] = weights.get(key, 0.0) + rate * (label - prediction) * value
            for chosen, other in comparisons:
                keys = sorted(set(chosen) | set(other))
                delta = {key: chosen.get(key, 0) - other.get(key, 0) for key in keys}
                margin = sum(weights.get(key, 0) * value for key, value in delta.items())
                gradient = 1 / (1 + math.exp(max(-30, min(30, margin))))
                for key, value in delta.items():
                    weights[key] = weights.get(key, 0) + rate * gradient * value / max(1, len(comparisons) / max(1, positives))
            for key in weights:
                weights[key] *= 1 - rate * 0.15
    criterion_weights = _train_criteria(examples, pairs)
    semantic_examples = sum(bool(semantic_features(option)) for option, _label in examples)
    return {"version": MODEL_VERSION, "positives": positives, "negatives": negatives,
            "comparisons": len(pairs), "event_counts": dict(sorted(event_counts.items())),
            "event_kinds": event_kinds, "semantic_examples": semantic_examples,
            "feature_schema": "hashed_text_v1+local_e5_vector_v1",
            "criterion_weights": criterion_weights,
            "weights": {key: round(value, 6) for key, value in weights.items()}}


def _train_criteria(examples, pairs):
    from editorial_steps import LOCAL_EDITORIAL_WEIGHTS

    prior = dict(LOCAL_EDITORIAL_WEIGHTS)
    def vector(option):
        values = option.get("editorial_local_criteria") or {}
        if not all(isinstance(values.get(k), (int, float)) and 0 <= values[k] <= 100 for k in prior):
            return None
        return {k: values[k] / 100 for k in prior}
    binary = [(v, y) for option, y in examples if (v := vector(option)) is not None]
    comparisons = [(a, b) for left, right in pairs
                   if (a := vector(left)) is not None and (b := vector(right)) is not None]
    if not comparisons and len({y for _, y in binary}) < 2:
        return prior
    weights = dict(prior)
    for _ in range(80):
        gradient = {k: 0.0 for k in prior}
        for values, label in binary:
            prediction = 1 / (1 + math.exp(-8 * (sum(weights[k] * values[k] for k in prior) - 0.5)))
            for k in prior:
                gradient[k] += (label - prediction) * values[k]
        for left, right in comparisons:
            delta = {k: left[k] - right[k] for k in prior}
            margin = sum(weights[k] * delta[k] for k in prior)
            residual = 1 / (1 + math.exp(8 * margin))
            for k in prior:
                gradient[k] += residual * delta[k]
        n = max(1, len(binary) + len(comparisons))
        for k in prior:
            weights[k] = max(0.02, min(0.40, weights[k] + 0.08 * (gradient[k] / n - 2 * (weights[k] - prior[k]))))
        total = sum(weights.values())
        weights = {k: value / total for k, value in weights.items()}
    return {k: round(v, 6) for k, v in weights.items()}


def load_model(path=None):
    path = Path(path or Path(__file__).with_name("editorial_preferences_model.json"))
    try:
        model = json.loads(path.read_text(encoding="utf-8"))
        if model.get("version") != MODEL_VERSION:
            return {}
        weights = model.get("criterion_weights")
        if weights:
            from editorial_steps import LOCAL_EDITORIAL_WEIGHTS
            if (set(weights) != set(LOCAL_EDITORIAL_WEIGHTS) or
                    not all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in weights.values()) or
                    abs(sum(weights.values()) - 1) > 0.001):
                model.pop("criterion_weights", None)
        return model
    except (OSError, ValueError, AttributeError):
        return {}


def preference_hint(option, model):
    if not model.get("positives") or not (model.get("negatives") or model.get("comparisons")):
        return None
    weights = model.get("weights") or {}
    z = sum(float(weights.get(key, 0)) * value for key, value in features(option).items())
    return 1 / (1 + math.exp(-max(-30, min(30, z))))
