"""Pure editorial-selection helpers.

The functions in this module deliberately do not call a provider, inspect the
review UI, or write queue data.  They provide stable signals and identity
rules which the provider-backed selection in :mod:`pregenerator` can use and
which local tests can exercise without an API key or a quota.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import re
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit, urlunsplit


# Keep the instructions general.  In particular, do not put named stories,
# people, dates, publishers, or other illustrative examples in this prompt.
SELECTION_CRITERIA_PROMPT = """
Apply the same editorial scale to every record.  Assess the concrete occurrence,
not just the importance of its subject or the past prominence of a participant.
Give weight to collective impact: a documented change affecting shared rights,
resources, services, safety, institutions, or collective memory is stronger when
the source explains who was affected and what changed.  Also assess factual
surprise: a precise, source-supported fact that overturns an expectation,
reveals a meaningful contrast, or makes the event unusually memorable can add
editorial value, but never invent or dramatize surprise.  Nostalgia is a signal
of public memory and recognition, not a substitute for a concrete fact or
consequence; use it only when the source gives the historical context clearly.

Classify the story phase as one of "beginning", "continuation", "outcome", or
"standalone".  Distinguish the start of a process from a later continuation or
reaction.  A continuation needs a distinct development or consequence; a
completed outcome may remain interesting through collective impact, lasting
meaning, nostalgia, or factual surprise.  Do not treat a prediction, intention,
or routine procedural step as a completed outcome.  Prefer the stronger
documented occurrence when the phases compete, while keeping factual and
historical context explicit.  A page format, list, gallery, credit, or label is
not itself an event: accept it only when the source supports a concrete,
independently understandable occurrence.
Treat a clipped, malformed, or incomplete source headline as a presentation
limitation, not evidence that the underlying occurrence is unimportant. Keep
the record eligible for deeper review when the available verified facts support
its relevance, and use the full source to resolve missing context.
Calibrate collective_impact_score to the documented breadth of the affected
population or system. Narrow or localized effects belong at the low end;
explicitly broad national, system-wide, or large-population reach belongs in a
materially high range even when it concerns one service or sector. Reserve the
highest scores for unusually extensive, source-confirmed reach. Distinguish
announced or intended coverage from confirmed implementation, and distinguish
the breadth of reach from the duration of its effects. Do not assign broad
reach from a country name, institution label, topic, or prediction alone.

Treat the first decisive public action that starts a broad change as a
beginning even when implementation follows later. Use continuation only for a
later extension, reaction, repetition, or distinct consequence. Do not let a
generic continuation label outweigh source evidence that the action begins the
change.
Compare verified occurrences from all available years for the target calendar
day. A completed event can rank first when its decisive start changed everyday
life, public services, rights, or institutions for a broad part of the public.
Do not lower its historical weight merely because its consequences later became
familiar or ended; require the source to document the scale and distinguish the
story's publication date from the event date.
Do not apply a blanket exclusion or boost from a topic label, format, source,
or familiar subject.  Judge the documented action, scale, consequence, and
evidence of each occurrence on its own merits; a category may qualify or fail
depending on those facts.

Assess the specific occurrence for readers in Portugal on the supplied target
edition date. Separate historical significance from current editorial interest:
a completed event may qualify through clearly documented collective impact,
public memory, or distinct historical meaning, but past fame or importance alone
does not make it interesting now. A Portuguese national or local story can
qualify at a smaller scale when its people, institutions, places, or consequences
are familiar to that audience. An international story must clear a substantially
higher threshold through exceptional global or cross-border scale, durable
consequences, or a strong, specific connection to Portugal; a prominent name or
important topic alone is not enough. Do not present a past or expired situation
as active on the target date.
""".strip()


STORY_PHASES = ("beginning", "continuation", "outcome", "standalone")

_STOPWORDS = {
    "a", "ao", "aos", "as", "com", "como", "da", "das", "de", "do", "dos",
    "e", "em", "este", "esta", "for", "foi", "mais", "na", "nas", "no", "nos",
    "o", "os", "ou", "para", "pela", "pelo", "por", "que", "sem", "sobre", "um",
    "uma", "uns", "umas", "the", "and", "for", "from", "in", "of", "on", "to",
    "with", "without", "was", "were", "this", "that",
}

_BEGINNING_TERMS = (
    "comeca", "inicia", "arranca", "lanca", "apresenta", "anuncia", "anunciou",
    "anunciam", "anunciado", "determina", "determinou", "ordena", "ordenou", "propoe",
    "proposta", "primeiro passo", "primeira fase", "entra em vigor", "launches",
    "starts", "begins", "announces", "proposes", "first step", "first phase",
)
_CONTINUATION_TERMS = (
    "continua", "prossegue", "mantem", "retoma", "prolonga", "prorroga", "renova",
    "volta a", "nova fase", "segunda fase", "mais uma vez", "ainda sem", "reacao",
    "reage", "continues", "ongoing", "further", "again", "renewed", "extension",
    "second phase", "reaction",
)
_OUTCOME_TERMS = (
    "conclui", "termina", "aprovou", "aprovado", "aprovada", "chumbou", "rejeitou",
    "decidiu", "assinou", "venceu", "demitiu", "demissao", "detido", "condenado",
    "morreu", "entrou em vigor", "resultado", "concluiu", "completed", "ended",
    "approved", "rejected", "decided", "signed", "won", "resigned", "convicted",
    "result",
)
_COLLECTIVE_TERMS = (
    # Generic scope/scale language only. Topic names are deliberately absent:
    # no subject area receives a hidden boost merely for being familiar.
    "afeta", "afetam", "abrange", "abrangente", "envolve", "impacto", "publico",
    "publica", "coletivo", "populacao", "comunidade", "milhares", "milhoes", "people",
    "affects", "broad", "public", "collective", "population", "community", "millions",
    "thousands",
)
_BROAD_SCOPE_PATTERNS = (
    re.compile(r"\b(?:em |por )?todo o pais\b"),
    re.compile(r"\b(?:a nivel nacional|a escala nacional|nacionalmente)\b"),
    re.compile(r"\btodo o territorio\b"),
    re.compile(r"\bpopulacao inteira\b|\btodo o sistema\b|\bsistema inteiro\b"),
    re.compile(r"\b(?:todos|todas|totalidade)\b.{0,80}\b(?:pais|territorio|sistema|populacao)\b"),
)
_SURPRISE_TERMS = (
    "surpreendente", "inesperado", "inedito", "revela", "descobre", "contraste", "recorde",
    "primeira vez", "pela primeira vez", "apesar de", "surprising", "unexpected", "reveals",
    "discovered", "contrast", "record", "first time", "despite",
)
_NOSTALGIA_TERMS = (
    "memoria", "memorias", "nostalgia", "recorda", "recordacao", "aniversario", "historico",
    "historica", "legado", "epoca", "geracao", "geracoes", "passado", "memories", "nostalgia",
    "remembers", "anniversary", "historical", "legacy", "era", "generation", "past",
)


def fold_text(value: Any) -> str:
    """Return lowercase, accent-free text suitable for stable comparisons."""

    normalized = unicodedata.normalize("NFKD", str(value or "")).casefold()
    return "".join(char for char in normalized if not unicodedata.combining(char))


def story_tokens(value: Any) -> set[str]:
    return {
        token for token in re.findall(r"[a-z0-9]{3,}", fold_text(value))
        if token not in _STOPWORDS
    }


def normalize_title_key(value: Any) -> str:
    """Normalize a title without including its publication date."""

    folded = fold_text(value)
    folded = re.sub(r"[^a-z0-9]+", " ", folded)
    return re.sub(r"\s+", " ", folded).strip()


def historical_source_fields(record: Mapping[str, Any] | None) -> dict[str, str]:
    """Return the source evidence needed for cross-edition story identity.

    The selected headline is deliberately kept separate from the generated
    display title.  A provider-backed historical comparison needs the source
    headline, URL, verified source date, and factual summary together; using
    only a rewritten title loses the central fact that paraphrased reports
    share.  Missing values remain empty instead of being inferred here.
    """

    if not isinstance(record, Mapping):
        return {"source_headline": "", "source_url": "", "source_news_date": "", "summary": ""}
    headline = (record.get("_source_headline") or record.get("source_headline")
                or record.get("source_title")
                or record.get("title") or record.get("headline") or "")
    source_url = (record.get("article_url") or record.get("source_url")
                  or record.get("canonical_url") or record.get("url") or "")
    source_date = (record.get("source_news_date") or record.get("source_published_at")
                   or record.get("source_date") or record.get("original_date") or "")
    summary = (record.get("summary") or record.get("source_summary")
               or record.get("ai_summary") or record.get("_source_context")
               or record.get("global_context") or record.get("fact")
               or record.get("source_excerpt") or "")
    return {
        "source_headline": str(headline).strip(),
        "source_url": str(source_url).strip(),
        "source_news_date": str(source_date).strip()[:10],
        "summary": str(summary).strip(),
    }


def exact_duplicate_key(record: Mapping[str, Any] | None) -> str:
    """Return an exact-story key independent of capture/publication date.

    A source-provided ``duplicate_key`` is authoritative.  An exact normalized
    headline is the primary fallback, followed by a stable story identifier or
    canonical source URL when no headline is available.  The date is intentionally
    absent so a repeated record found on another calendar date cannot re-enter
    selection.  The archive's duplicate key is built from the central source
    headline, so it remains an identity signal rather than a topical keyword.
    The key is empty when there is no usable headline, leaving URL/year
    identity to the archive and shortlist layers.
    """

    if not isinstance(record, Mapping):
        return ""
    supplied = normalize_title_key(record.get("duplicate_key"))
    if supplied:
        return "duplicate:" + supplied
    title = (record.get("_source_headline") or record.get("source_headline")
             or record.get("title") or record.get("headline"))
    normalized = normalize_title_key(title)
    if len(normalized) >= 12:
        return "title:" + normalized
    for field in ("story_id", "event_id", "source_id", "article_id"):
        supplied = normalize_title_key(record.get(field))
        if supplied:
            return f"{field}:{supplied}"
    source_url = str(record.get("canonical_url") or record.get("article_url") or "").strip()
    if source_url:
        try:
            parsed = urlsplit(source_url)
            if parsed.scheme and parsed.netloc:
                source_url = urlunsplit((parsed.scheme.casefold(), parsed.netloc.casefold(),
                                         parsed.path.rstrip("/"), parsed.query, ""))
        except ValueError:
            source_url = source_url.casefold().rstrip("/")
        if source_url:
            return "url:" + source_url
    return ""


def same_published_source(candidate: Mapping[str, Any], published: Mapping[str, Any]) -> bool:
    """Recognize the same documented source without conflating recurring events.

    A shared URL, date and source headline are insufficient when both records
    contain conflicting factual summaries: publishers can update an article
    while retaining all three.  If a summary is missing, the exact source
    identity remains the strongest available evidence; otherwise leave a
    mismatch for semantic comparison of the event and central information.
    """
    from archive_news_index import canonical_article_url

    candidate_summary = normalize_title_key(historical_source_fields(candidate)["summary"])
    published_summary = normalize_title_key(historical_source_fields(published)["summary"])
    if candidate_summary and published_summary and candidate_summary != published_summary:
        return False

    def identity(item):
        url = str(item.get("original_article_url") or item.get("source_url")
                  or item.get("article_url") or item.get("canonical_url") or item.get("url") or "").strip()
        url = re.sub(r"^https?://(?:www\.)?arquivo\.pt/(?:noFrame/)?(?:replay|wayback)/\d{14}(?:[a-z_]+)?/",
                     "", url, flags=re.I)
        day = str(item.get("source_news_date") or item.get("source_published_at")
                  or item.get("source_date") or "")[:10]
        headline = normalize_title_key(item.get("_source_headline") or item.get("source_headline") or "")
        if not url.startswith(("http://", "https://")) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            return None
        try:
            date.fromisoformat(day)
            return canonical_article_url(url), day, headline
        except ValueError:
            return None

    left, right = identity(candidate), identity(published)
    return bool(left and right and left[0] == right[0] and left[1] == right[1]
                and left[2] and left[2] == right[2])


def deduplicate_exact_stories(records: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Keep the first record for each exact story, across all dates.

    Records without an exact key are retained.  This is deliberately stable so
    the archive's search order remains deterministic and no scoring is needed
    merely to decide which duplicate survives.
    """

    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, Mapping):
            continue
        row = dict(record)
        key = exact_duplicate_key(row)
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        result.append(row)
    return result


def _contains_any(text: str, terms: Iterable[str]) -> int:
    return sum(1 for term in terms if term in text)


def classify_story_phase(record: Mapping[str, Any] | None) -> str:
    """Classify a documented occurrence as beginning/continuation/outcome.

    This is only a deterministic hint.  Provider-backed editorial decisions
    remain authoritative and may override it when the source context is richer
    than its headline.
    """

    if not isinstance(record, Mapping):
        return "standalone"
    supplied = fold_text(record.get("story_phase"))
    aliases = {
        "inicio": "beginning", "início": "beginning", "beginning": "beginning",
        "continuacao": "continuation", "continuação": "continuation", "continuation": "continuation",
        "desfecho": "outcome", "resultado": "outcome", "outcome": "outcome",
        "evento_unico": "standalone", "evento unico": "standalone", "standalone": "standalone",
    }
    if supplied in aliases:
        return aliases[supplied]
    text = fold_text(" ".join(str(record.get(key) or "") for key in (
        "title", "_source_headline", "source_headline", "summary", "_source_context",
        "global_context", "ai_summary", "fact",
    )))
    if _contains_any(text, _CONTINUATION_TERMS):
        return "continuation"
    if _contains_any(text, _BEGINNING_TERMS):
        return "beginning"
    if _contains_any(text, _OUTCOME_TERMS):
        return "outcome"
    return "standalone"


def editorial_signals(record: Mapping[str, Any] | None) -> dict[str, Any]:
    """Compute provider-independent editorial signals in the 0--100 range."""

    if not isinstance(record, Mapping):
        return {
            "collective_impact": 0,
            "factual_surprise": 0,
            "nostalgia": 0,
            "story_phase": "standalone",
        }
    text = fold_text(" ".join(str(record.get(key) or "") for key in (
        "title", "_source_headline", "source_headline", "summary", "_source_context",
        "global_context", "ai_summary", "fact",
    )))
    title = fold_text(record.get("title") or record.get("_source_headline") or record.get("source_headline"))
    quantities = len(re.findall(r"\b\d+(?:[.,]\d+)?\s*(?:%|mil|milhoes?|milhao|million|millions|euros?|€)\b", text))
    collective = min(100, 25 + 13 * min(_contains_any(text, _COLLECTIVE_TERMS), 4)
                     + 10 * min(quantities, 2)
                     + (12 if re.search(r"\b(?:milhares?|milhoes?|millions?|thousands?)\b", text) else 0))
    if any(pattern.search(text) for pattern in _BROAD_SCOPE_PATTERNS):
        collective = max(collective, 75)
    surprise = min(100, 18 + 16 * min(_contains_any(text, _SURPRISE_TERMS), 3)
                   + 11 * min(quantities, 2)
                   + (10 if re.search(r"\b(?:primeir[oa]|first|recorde|record)\b", title) else 0))
    nostalgia = min(100, 12 + 15 * min(_contains_any(text, _NOSTALGIA_TERMS), 4)
                    + (10 if re.search(r"\b(?:ha|h[aá])\s+\d+\s+anos?\b", text) else 0))
    phase = classify_story_phase(record)
    return {
        "collective_impact": int(collective),
        "factual_surprise": int(surprise),
        "nostalgia": int(nostalgia),
        "story_phase": phase,
    }


def enrich_editorial_signals(record: Mapping[str, Any] | None, *, overwrite: bool = False) -> dict[str, Any]:
    """Copy a record and attach stable signals without altering its source fields."""

    row = dict(record or {})
    signals = editorial_signals(row)
    row.setdefault("story_phase", signals["story_phase"])
    row.setdefault("collective_impact_score", signals["collective_impact"])
    row.setdefault("factual_surprise_score", signals["factual_surprise"])
    row.setdefault("nostalgia_score", signals["nostalgia"])
    if overwrite or not isinstance(row.get("editorial_selection_signals"), Mapping):
        row["editorial_selection_signals"] = signals
    else:
        merged = dict(signals)
        merged.update(row["editorial_selection_signals"])
        row["editorial_selection_signals"] = merged
    return row


def _coerce_day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "")[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def historical_day_records(records: Iterable[Mapping[str, Any]], target_date: date) -> list[dict[str, Any]]:
    """Return all earlier publication years for the target month/day.

    No year window is applied here.  Operational batching belongs to the
    archive reader; editorial history should retain every year it receives.
    """

    result = []
    for record in records:
        if not isinstance(record, Mapping):
            continue
        day = _coerce_day(record.get("source_news_date") or record.get("source_published_at")
                          or record.get("original_date") or record.get("date"))
        if day and day.month == target_date.month and day.day == target_date.day and day.year < target_date.year:
            result.append(dict(record))
    return result


def real_recent_publications(history: Iterable[Mapping[str, Any]], current_date: date,
                             *, days: int = 30) -> list[dict[str, Any]]:
    """Return distinct, actually published posts in the preceding window."""

    if days < 1:
        return []
    start = current_date - timedelta(days=days)
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in history:
        if not isinstance(item, Mapping) or item.get("published") is not True:
            continue
        status = str(item.get("status") or "").casefold()
        if status and status != "published":
            continue
        # Saturation is about what was actually published during the rolling
        # window. The edition date can be corrected or moved in the calendar,
        # so prefer the publication timestamp when it is available.
        day = _coerce_day(item.get("published_at") or item.get("date") or item.get("edition"))
        if not day or not (start <= day < current_date):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        identity = str(item.get("post_id") or item.get("id") or "")
        if not identity:
            identity = f"{day.isoformat()}|{item.get('slot', '')}|{normalize_title_key(title)}"
        if identity in seen:
            continue
        seen.add(identity)
        result.append(dict(item))
    result.sort(key=lambda row: (_coerce_day(row.get("published_at") or row.get("date") or row.get("edition")) or date.min,
                                str(row.get("slot") or ""), str(row.get("post_id") or row.get("id") or "")))
    return result


def is_saturated_by_three_posts(candidate: Mapping[str, Any], recent_posts: Iterable[Mapping[str, Any]]) -> bool:
    """Fast exact-angle saturation check used before a provider comparison."""

    key = normalize_title_key(candidate.get("title") or candidate.get("_source_headline"))
    if not key:
        return False
    matches = 0
    for post in recent_posts:
        if normalize_title_key(post.get("title")) == key:
            matches += 1
    return matches >= 3


__all__ = [
    "SELECTION_CRITERIA_PROMPT", "STORY_PHASES", "classify_story_phase",
    "deduplicate_exact_stories", "editorial_signals", "enrich_editorial_signals",
    "exact_duplicate_key", "fold_text", "historical_day_records",
    "historical_source_fields",
    "is_saturated_by_three_posts", "normalize_title_key", "real_recent_publications", "same_published_source",
    "story_tokens",
]
