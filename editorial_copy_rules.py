"""Deterministic checks for standalone Portuguese editorial headlines."""

import re
import unicodedata


_RELATIVE_TIME = re.compile(
    r"\b(?:hoje|ontem|amanh[ãa]|anteontem|agora|nesta semana|esta semana|"
    r"(?:pr[oó]xim[oa]s?|passad[oa]s?|[uú]ltim[oa]s?)\s+(?:ano|m[eê]s|semana|dia)s?|"
    r"(?:ano|m[eê]s|semana|dia)\s+(?:seguinte|passad[oa]|pr[oó]xim[oa]))\b", re.I)


def has_relative_time(text):
    """Detect time references that depend on the source's publication date."""
    return bool(_RELATIVE_TIME.search(str(text or "")))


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
    high_floor = 75 if scope == "portugal" else 86
    lower_floor = 60 if scope == "portugal" else 75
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
