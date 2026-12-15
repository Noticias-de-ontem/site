"""Small, reproducible preference model trained on explicit human decisions only."""

import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path

FIRST_EDITION = "2026-10-23"
MODEL_VERSION = 1
BUCKETS = 256


def _tokens(text):
    folded = unicodedata.normalize("NFKD", str(text or "").lower())
    return re.findall(r"[a-z0-9]{3,}", "".join(c for c in folded if not unicodedata.combining(c)))


def features(option):
    """Use stable hashed text features and a few explicit editorial attributes."""
    words = _tokens(option.get("title")) + _tokens(option.get("summary"))[:35]
    words += ["category_" + "_".join(_tokens(option.get("category"))),
              "scope_" + str(option.get("audience_scope") or "unknown")]
    result = {}
    for word in sorted(set(words)):
        bucket = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=4).digest(), "big") % BUCKETS
        result[str(bucket)] = 1.0
    result["bias"] = 1.0
    return result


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
                    or event.get("action") != "option_rejected" or not event.get("reason")):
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
    for post in posts:
        if not isinstance(post, dict) or str(post.get("date", "")) < FIRST_EDITION:
            continue
        for event in post.get("review_events") or []:
            if isinstance(event, dict) and event.get("actor") == "human":
                action = str(event.get("action") or "unknown")
                event_counts[action] = event_counts.get(action, 0) + 1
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
    return {"version": MODEL_VERSION, "positives": positives, "negatives": negatives,
            "comparisons": len(pairs), "event_counts": dict(sorted(event_counts.items())),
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
