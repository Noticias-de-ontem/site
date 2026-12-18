"""Deterministic checks for standalone Portuguese editorial headlines."""

import re
import unicodedata


# The profile prefers shorter headlines and leaves a small amount of room for
# rendering.  This is a gate for the technical maximum.  A separate audit
# warning is used for headlines between 61 and 70 characters.
EDITORIAL_HEADLINE_MAX_CHARS = 70
EDITORIAL_HEADLINE_PREFERRED_CHARS = 60
_EDITORIAL_METADATA_ARTIFACT = re.compile(
    r"(?:\ufffd|Ã[\u0080-\u00ff]|Â[\u0080-\u00bf]|"
    r"â(?:€|€™|€œ|€\x9d)|ð[\u0080-\u00ff]|"
    r"[\u0400-\u052f\u2e80-\u9fff\uac00-\ud7af])"
)


_RELATIVE_TIME = re.compile(
    r"\b(?:hoje|ontem|amanh[ãa]|anteontem|agora|nesta semana|esta semana|"
    r"(?:pr[oó]xim[oa]s?|passad[oa]s?|[uú]ltim[oa]s?)\s+(?:ano|m[eê]s|semana|dia)s?|"
    r"(?:ano|m[eê]s|semana|dia)\s+(?:seguinte|passad[oa]|pr[oó]xim[oa]))\b", re.I)


def has_relative_time(text):
    """Detect time references that depend on the source's publication date."""
    return bool(_RELATIVE_TIME.search(str(text or "")))


def headline_exceeds_limit(title):
    """Return whether a headline cannot fit the social-card layout safely."""
    return len(str(title or "").strip()) > EDITORIAL_HEADLINE_MAX_CHARS


def headline_needs_concision(title):
    """Return whether a headline exceeds the profile's preferred length."""
    length = len(str(title or "").strip())
    return EDITORIAL_HEADLINE_PREFERRED_CHARS < length <= EDITORIAL_HEADLINE_MAX_CHARS


def has_editorial_metadata_artifact(value):
    """Detect encoding or non-Latin model leakage in Portuguese metadata."""
    return bool(_EDITORIAL_METADATA_ARTIFACT.search(str(value or "")))


def external_suggestion_key(suggestion):
    """Build a stable identity for cross-slot suggestion diversity checks."""
    if not isinstance(suggestion, dict):
        return ""
    source = str(suggestion.get("source_url") or "").strip()
    if source:
        return "url:" + source.rstrip("/").casefold()
    title = " ".join(str(suggestion.get("title") or "").split()).casefold()
    return "title:" + title if title else ""


def headline_summary_share_subject(title, summary):
    """Detect obvious shifts in focus between a headline and its summary.

    Low overlap needs a separate semantic review because faithful paraphrases
    can use different words.
    """
    stop = {"para", "pela", "pelo", "como", "mais", "entre", "sobre", "apos", "esta", "este",
            "esse", "essa", "uma", "umas", "seus", "suas", "será", "foi", "sido"}

    def words(value):
        folded = "".join(c for c in unicodedata.normalize("NFKD", str(value or "").casefold())
                         if not unicodedata.combining(c))
        return {word for word in re.findall(r"[a-z0-9]{4,}", folded) if word not in stop}

    left, right = words(title), words(summary)
    # Match exact words or a simple plural. Shared prefixes can link unrelated
    # subjects and conceal a headline that describes a different claim.
    return bool(left & right or any(a == b + "s" or b == a + "s" for a in left for b in right))


def has_incomplete_copy(value):
    """Detect a cut-off sentence before captions receive their standard footer."""
    text = str(value or "").split("\n\nEste post", 1)[0].strip()
    if not text:
        return True
    return bool(re.search(r"[,;:]$|(?:^|\s)(?:e|ou|mas|a|o|as|os|ao|aos|à|às|de|da|do|dos|das|que|com|para|por|no|na|nos|nas)\s*[.!?]?$", text, re.I)
                or text.count("(") != text.count(")") or text.count("“") != text.count("”")
                or text.count('"') % 2 or text.count("«") != text.count("»"))


def specific_headline(title):
    text = str(title or "")
    folded = "".join(c for c in unicodedata.normalize("NFKD", text.lower())
                     if not unicodedata.combining(c))
    if re.match(r"^(?:(?:a|o|as|os)\s+)?(?:primeir[oa]s?\s+)?(?:reac(?:ao|oes)|respostas?)\b", folded):
        return False
    action = re.search(r"\b(?:aprov|rejeit|decid|anunci|revel|determin|orden|admit|autoriz|"
                       r"conden|proib|criou|cria|fecha|fechou|reduz|aument|"
                       r"morre|faleceu|afirm|disse|diz|explic|alert|prev[eê]|"
                       r"lanc[cç]|apresent|vota|eleit|demit|renunci|assina|"
                       r"entra|entrou|suspende|proibe|regista|registou)\w*\b", folded)
    if (re.search(r"\bsobre\b", folded) or ":" in text) and not action:
        return False
    if (re.match(r"^(?:morreu|faleceu)\b", folded) and "," not in text
            and not re.search(r"\b(?:ex|antig[oa]|antig[oa]s|presidente|ministro|ministra|"
                              r"escritor|escritora|jornalista|artista|cientista|ator|atriz)\b", folded)):
        return False
    if re.search(r"\b(?:deve|devem|deveria|deveriam)\b", folded) and not re.search(
            r"\b(?:decid|aprov|determin|orden|conden|obriga|tribunal)\w*\b", folded):
        return False
    return True


def reviewed_interest_tier(option):
    """Return a verified interest tier, or None when the reviews disagree too far."""
    review = option.get("independent_editorial_review") or {}
    if review.get("source_match") is not True or review.get("current_relevance") is not True:
        return None
    try:
        score = min(float(option["audience_interest_score"]), float(review["interest"]))
    except (KeyError, TypeError, ValueError):
        return None
    scope = option.get("audience_scope")
    if scope not in {"portugal", "international"} or not 0 <= score <= 100:
        return None
    relevance = option.get("relevance") if isinstance(option.get("relevance"), dict) else None
    if relevance is not None:
        try:
            weighted = float(relevance.get("weighted_score"))
        except (TypeError, ValueError):
            return None
        if not 0 <= weighted <= 100:
            return None
    else:
        # Legacy records may not carry the classification. They remain
        # auditable, while newly generated records are checked by the
        # generation gate in ``pregenerator``.
        weighted = None
    high_floor = 75 if scope == "portugal" else 86
    lower_floor = 60 if scope == "portugal" else 75
    # Audience interest cannot promote a routine item into the high tier. A
    # lower floor still permits smaller national stories when the review marks
    # them explicitly as lower relevance.
    if weighted is not None:
        relevance_floor = (35 if scope == "portugal" else 65) if score >= high_floor else (25 if scope == "portugal" else 55)
        if weighted < relevance_floor:
            return None
    expected = "high" if score >= high_floor else "lower_relevance" if score >= lower_floor else None
    return expected if option.get("editorial_tier") == expected else None


def needs_quality_refresh(post):
    """Only pending drafts can be refreshed automatically."""
    from en_sync import is_valid_article_url

    if str(post.get("status", "pending")).lower() != "pending":
        return False
    options = post.get("options") or []
    return (len(options) != 5 or len(post.get("external_suggestions") or []) != 3
            or any(not isinstance(option, dict) or not specific_headline(option.get("title"))
                   or headline_exceeds_limit(option.get("title"))
                   or has_editorial_metadata_artifact((option.get("relevance") or {}).get("justification"))
                   or has_editorial_metadata_artifact((option.get("independent_editorial_review") or {}).get("reason"))
                   or any(has_relative_time(option.get(key)) for key in ("title", "summary", "caption", "overlay_description"))
                   or any(has_incomplete_copy(option.get(key)) for key in ("summary", "caption", "overlay_description"))
                   or not is_valid_article_url(option.get("article_url"))
                   or (not headline_summary_share_subject(option.get("title"), option.get("summary"))
                       and option.get("headline_fact_alignment_verified") is not True)
                   or not reviewed_interest_tier(option) for option in options))


def needs_day_quality_refresh(posts):
    pending = [post for post in posts if str(post.get("status", "pending")).lower() == "pending"]
    if any(needs_quality_refresh(post) for post in pending):
        return True
    suggestion_keys = [
        {key for key in (external_suggestion_key(item) for item in post.get("external_suggestions") or []) if key}
        for post in pending
    ]
    if len(suggestion_keys) == 2 and suggestion_keys[0] & suggestion_keys[1]:
        return True
    if len(pending) == 2:
        return sum(reviewed_interest_tier(option) == "high" for post in pending
                   for option in post.get("options", [])) < 8
    return False


def hidden_pending_review_ids(posts):
    """Hide incomplete or outdated Portuguese drafts until they are regenerated."""
    from collections import defaultdict
    from editorial_calendar import is_calendar_edition

    days = defaultdict(list)
    for post in posts:
        if (post.get("lang", "pt") == "pt" and post.get("date")
                and is_calendar_edition(post)):
            days[post["date"]].append(post)
    return {post.get("id") for day in days.values() if needs_day_quality_refresh(day)
            for post in day if post.get("id")
            and str(post.get("status", "pending")).lower() == "pending"}
