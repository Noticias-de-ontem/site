"""Deterministic checks for standalone Portuguese editorial headlines."""

import re
import unicodedata
from datetime import date as _date


_SOURCE_STOPWORDS = {
    "a", "ao", "aos", "as", "com", "da", "das", "de", "do", "dos", "e", "em",
    "na", "nas", "no", "nos", "o", "os", "para", "pela", "pelas", "pelo", "pelos",
    "por", "que", "se", "um", "uma", "uns", "umas",
}


def source_title_matches(option):
    """Check whether a headline retains identifying words from its source."""
    def tokens(value):
        folded = unicodedata.normalize("NFKD", str(value or "").casefold())
        folded = "".join(char for char in folded if not unicodedata.combining(char))
        return {word for word in re.findall(r"[a-z0-9À-ÿ]{3,}", folded)
                if word not in _SOURCE_STOPWORDS and not word.isdigit()}

    source, title = tokens(option.get("source_headline")), tokens(option.get("title"))
    if not source or not title:
        return None
    shared = source & title
    if len(shared) >= (1 if min(len(source), len(title)) <= 2 else 2):
        return True
    overlap = len(title & tokens(option.get("editorial_source_excerpt")))
    return bool((shared and overlap >= 3 and overlap / len(title) >= 0.8)
                or (overlap >= 4 and overlap / len(title) >= 0.65))


# The profile prefers shorter headlines and leaves a small amount of room for
# rendering.  This is a gate for the technical maximum.  A separate audit
# warning is used for headlines between 61 and 70 characters.
EDITORIAL_HEADLINE_MAX_CHARS = 70
EDITORIAL_HEADLINE_PREFERRED_CHARS = 60
RELEVANCE_FLOORS = {"portugal": {"high": 35, "lower_relevance": 25},
                    "international": {"high": 65, "lower_relevance": 55}}
_EDITORIAL_METADATA_ARTIFACT = re.compile(
    r"(?:\ufffd|Ã[\u0080-\u00ff]|Â[\u0080-\u00bf]|"
    r"â(?:€|€™|€œ|€\x9d)|ð[\u0080-\u00ff]|"
    r"[\u0400-\u052f\u2e80-\u9fff\uac00-\ud7af])"
)


_RELATIVE_TIME = re.compile(
    r"\b(?:hoje|ontem|amanh[ãa]|anteontem|agora|nesta semana|esta semana|"
    r"(?:pr[oó]xim[oa]s?|passad[oa]s?|[uú]ltim[oa]s?)\s+(?:ano|m[eê]s|semana|dia)s?|"
    r"(?:ano|m[eê]s|semana|dia)\s+(?:seguinte|passad[oa]|pr[oó]xim[oa]))\b", re.I)


_SCHEDULED_MARKER = re.compile(
    r"\b(?:vai|vao|ira|irao|sera|serao|devera|deverao|pode|podem|podera|poderao|will|"
    r"previsto|prevista|previstos|previstas|marcado|marcada|marcados|marcadas|"
    r"agendado|agendada|agendados|agendadas|"
    r"fechara|fecharao|encerrara|encerrarao|suspendera|suspenderao|"
    r"decretara|decretarao|implementara|implementarao)\b")
_SCHEDULED_DAY = re.compile(r"\b(?:no |a partir d[oa] |para o )?dia\s+(\d{1,2})\b(?!\s+de\b)")
_SCHEDULED_ACTION = re.compile(
    r"\b(?:fech\w*|encerr\w*|suspend\w*|suspens\w*|decret\w*|proib\w*|"
    r"implement\w*|orden\w*|determin\w*|aprov\w*|decid\w*|"
    r"vot\w*|inaugur\w*|conclu\w*|reabert\w*|evacu\w*|interdit\w*|"
    r"transfer\w*|regulament\w*|aplic\w*)\b")
_UNSUPPORTED_SCHEDULE = re.compile(
    r"\b(?:proposta|propoe|pretende|planeia|planeja|estuda|pede|exige|solicita|"
    r"sugere|admite|quer|promete|pode|podera|poderia|talvez|possivelmente)\b")
_CONFIRMED_ACTION = re.compile(
    r"\b(?:anunci\w*|confirm\w*|decis\w*|decret\w*|determin\w*|"
    r"orden\w*|aprov\w*|estabelec\w*|ordem|decisao)\b")
_SCHEDULE_ACTION_FAMILIES = (
    r"\b(?:fech|encerr)\w*\b", r"\b(?:suspend|suspens)\w*\b",
    r"\bdecret\w*\b", r"\bproib\w*\b", r"\bimplement\w*\b",
    r"\b(?:orden|ordem)\w*\b", r"\bdetermin\w*\b", r"\baprov\w*\b",
    r"\b(?:decid|decis)\w*\b", r"\bvot\w*\b", r"\binaugur\w*\b",
    r"\bconclu\w*\b", r"\breabert\w*\b", r"\bevacu\w*\b",
    r"\binterdit\w*\b", r"\btransfer\w*\b", r"\bregulament\w*\b",
    r"\baplic\w*\b",
)
_BOUNDED_PERIOD = re.compile(
    r"\b(?:ate|until|through)\s+(?:(?:\d{1,2})\s+de\s+)?"
    r"(?:janeiro|fevereiro|marco|abril|maio|junho|julho|agosto|setembro|"
    r"outubro|novembro|dezembro|january|february|march|april|may|june|"
    r"july|august|september|october|november|december|pascoa|easter)\b"
)
_ACTIVE_HEADLINE_ACTION = re.compile(
    r"\b(?:fech(?:a|am)|encerr(?:a|am)|suspend(?:e|em)|proib(?:e|em)|"
    r"implementa(?:m)?|decreta(?:m)?|determina(?:m)?|ordena(?:m)?|"
    r"aprova(?:m)?|decide(?:m)?|vota(?:m)?|inaugura(?:m)?|conclui(?:em)?|"
    r"termina(?:m)?|comeca(?:m)?|inicia(?:m)?|aplica(?:m)?|"
    r"(?:entra|entram)\s+em\s+vigor|vai|vao|ira|irao|will)\b"
)


def _fold_copy_text(value):
    normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def _has_scheduled_day(value, source_date):
    try:
        published_day = int(str(source_date)[:10].rsplit("-", 1)[-1])
    except (TypeError, ValueError):
        return False
    return any(published_day < int(match.group(1)) <= 31
               for match in _SCHEDULED_DAY.finditer(_fold_copy_text(value)))


def _has_scheduled_marker(value, source_date=""):
    text = _fold_copy_text(value)
    return bool(_SCHEDULED_MARKER.search(text) or _has_scheduled_day(text, source_date))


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


def meets_relevance_floor(option, tier):
    scope = option.get("audience_scope")
    floor = RELEVANCE_FLOORS.get(scope, {}).get(tier)
    relevance = option.get("relevance") if isinstance(option.get("relevance"), dict) else {}
    try:
        score = float(relevance.get("weighted_score"))
    except (TypeError, ValueError):
        return False
    return floor is not None and floor <= score <= 100


def changes_future_to_completed(source_headline, source_date, *generated_fields):
    """Detect an explicitly scheduled action rewritten as a completed result."""
    source = _fold_copy_text(source_headline)
    if not _has_scheduled_marker(source, source_date):
        return False
    actions = (
        (r"\b(?:fech|encerr)\w*\b",
         r"\b(?:fech(?:a|am|ou|aram|ado|ada|ados|adas)|encerr(?:a|am|ou|aram|ado|ada|ados|adas))\b"),
        (r"\b(?:suspend|decret|proib|implement|orden|determin|decid|limit|reabert|cort|retom)\w*\b",
         r"\b(?:suspend(?:e|em|eu|eram|ido|ida|idos|idas)|decret(?:a|am|ou|aram|ado|ada|ados|adas)|"
         r"proib(?:e|em|iu|iram|ido|ida|idos|idas)|implement(?:a|am|ou|aram|ado|ada|ados|adas)|"
         r"orden(?:a|am|ou|aram|ado|ada|ados|adas)|determin(?:a|am|ou|aram|ado|ada|ados|adas)|"
         r"decid(?:e|em|iu|iram|ido|ida|idos|idas)|limit(?:a|am|ou|aram|ado|ada|ados|adas)|"
         r"reabert(?:a|as|o|os)|cort(?:a|am|ou|aram|ado|ada|ados|adas)|"
         r"retom(?:a|am|ou|aram|ado|ada|ados|adas))\b"),
        (r"\baprov\w*\b", r"\b(?:aprova(?:m)?|aprovou|aprovaram|aprovad[oa]s?)\b"),
        (r"\b(?:vot|eleger|eleic)\w*\b",
         r"\b(?:vota(?:m)?|votou|votaram|votad[oa]s?|elege(?:m)?|elegeu|elegeram|eleit[oa]s?)\b"),
        (r"\b(?:inaugur|conclu)\w*\b",
         r"\b(?:inaugura(?:m)?|inaugurou|inauguraram|inaugurad[oa]s?|conclui|concluem|concluiu|conclu[ií]ram|conclu[ií]d[oa]s?)\b"),
        (r"\b(?:pass|entr)\w*\b", r"\b(?:passa(?:m)?|passou|passaram|entra(?:m)?|entrou|entraram)\b"),
    )
    for field in generated_fields:
        generated = _fold_copy_text(field)
        # A faithful future/scheduled formulation is not a completed claim.
        # Evaluate each field independently so a scheduled title cannot hide a
        # completed assertion in its summary or caption.
        if _has_scheduled_marker(generated, source_date):
            continue
        if any(re.search(action, source) and re.search(completed, generated)
               for action, completed in actions):
            return True
    return False


def historical_scheduled_headline_is_active(source_headline, source_context, source_date,
                                             edition_date, title):
    """Detect a time-sensitive action still phrased as active in a later edition.

    This gate is intentionally narrow: it applies to an older source that
    describes an action bounded by a concrete calendar period, and only when
    the generated headline still uses an active or future action verb. It does
    not reject historical noun or participial headlines, nor does it infer that
    an open-ended event has ended.
    """
    try:
        published = _date.fromisoformat(str(source_date)[:10])
        edition = (edition_date if isinstance(edition_date, _date)
                   else _date.fromisoformat(str(edition_date)[:10]))
    except (TypeError, ValueError):
        return False
    if published.year >= edition.year:
        return False
    source = _fold_copy_text(" ".join(str(value or "") for value in (source_headline, source_context)))
    generated = _fold_copy_text(title)
    if not _BOUNDED_PERIOD.search(source):
        return False
    if not _ACTIVE_HEADLINE_ACTION.search(generated):
        return False
    return any(re.search(action, source) and re.search(action, generated)
               for action in _SCHEDULE_ACTION_FAMILIES)


def confirmed_scheduled_action(source_headline, source_context="", title=""):
    """Return whether a future-form action is source-supported and concrete."""
    headline = _fold_copy_text(source_headline)
    context = _fold_copy_text(source_context)
    display = _fold_copy_text(title)
    if not display or not _SCHEDULED_MARKER.search(display) or not _SCHEDULED_ACTION.search(display):
        return False
    # A proposal, intention, request or possibility is not a confirmed action.
    if _UNSUPPORTED_SCHEDULE.search(display):
        return False
    source = " ".join(part for part in (headline, context) if part)
    if (not source
            or re.search(r"\b(?:nao|sem)\s+(?:foi\s+)?confirmad", source)
            or re.search(r"\b(?:sem|nao)\s+(?:ha\s+|existe\s+|foi\s+tomad[ao]\s+)?decisao\b", source)):
        return False
    # A confirmation of an unrelated action cannot support the proposed title.
    if not any(re.search(action, source) and re.search(action, display)
               for action in _SCHEDULE_ACTION_FAMILIES):
        return False
    if _UNSUPPORTED_SCHEDULE.search(source) and not _CONFIRMED_ACTION.search(source):
        return False
    if _CONFIRMED_ACTION.search(source):
        return True
    if not _SCHEDULED_MARKER.search(source):
        return False
    # Definitive future auxiliaries state a scheduled action; tentative forms
    # still require an explicit confirmation in the source.
    if re.search(r"\b(?:devera|deverao|podera|poderao|previsto|prevista|previstos|previstas)\b", display):
        return False
    return bool(re.search(r"\b(?:vai|vao|ira|irao|sera|serao|will|"
                         r"fechara|fecharao|encerrara|encerrarao|suspendera|suspenderao|"
                         r"decretara|decretarao|implementara|implementarao)\b", display))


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


def has_unfinished_sentence(value):
    """Detect generated prose that stops before its sentence terminator."""
    text = str(value or "").split("\n\nEste post", 1)[0].strip()
    return (has_incomplete_copy(text)
            or not re.search(r'[.!?][”»\"\')\]]*$', text)
            or text.endswith(("...", "…")))


def has_truncated_headline(value):
    """Flag headlines at the generation boundary or ending in a fragment."""
    text = str(value or "").strip()
    return (not text or len(text) >= EDITORIAL_HEADLINE_MAX_CHARS
            or text.endswith(("...", "…"))
            or bool(re.search(r"\s(?:a partir|para (?:um|uma|novo|nova|novos|novas))$", text, re.I)))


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
        tier = "high" if score >= high_floor else "lower_relevance"
        if not meets_relevance_floor(option, tier):
            return None
    expected = "high" if score >= high_floor else "lower_relevance" if score >= lower_floor else None
    return expected if option.get("editorial_tier") == expected else None


def needs_quality_refresh(post):
    """Only pending drafts can be refreshed automatically."""
    from en_sync import is_valid_article_url

    if str(post.get("status", "pending")).lower() != "pending":
        return False
    options = post.get("options") or []
    suggestions = post.get("external_suggestions") or []
    suggestion_keys = {external_suggestion_key(item) for item in suggestions} - {""}
    return (len(options) != 5 or len(suggestions) != 3 or len(suggestion_keys) != 3
            or any(not isinstance(option, dict) or not specific_headline(option.get("title"))
                   or has_truncated_headline(option.get("title"))
                   or headline_exceeds_limit(option.get("title"))
                   or changes_future_to_completed(option.get("source_headline"), option.get("source_news_date"),
                                                  *(option.get(key) for key in ("title", "summary", "caption")))
                   or historical_scheduled_headline_is_active(
                       option.get("source_headline"), option.get("editorial_source_excerpt"),
                       option.get("source_news_date"), post.get("date"), option.get("title"))
                   or has_editorial_metadata_artifact((option.get("relevance") or {}).get("justification"))
                   or has_editorial_metadata_artifact((option.get("independent_editorial_review") or {}).get("reason"))
                   or any(has_relative_time(option.get(key)) for key in ("title", "summary", "caption", "overlay_description"))
                   or any(has_unfinished_sentence(option.get(key)) for key in ("summary", "caption"))
                   or (option.get("overlay_description") != option.get("title")
                       and has_unfinished_sentence(option.get("overlay_description")))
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
    from editorial_calendar import EDITORIAL_PIPELINE_VERSION, EDITORIAL_SELECTION_VERSION, is_calendar_edition

    days = defaultdict(list)
    for post in posts:
        if (post.get("lang", "pt") == "pt" and post.get("date")
                and is_calendar_edition(post)):
            days[post["date"]].append(post)
    return {post.get("id") for day in days.values()
            if (needs_day_quality_refresh(day) or any(
                str(post.get("status", "pending")).lower() == "pending"
                and (post.get("editorial_pipeline_version") != EDITORIAL_PIPELINE_VERSION
                     or post.get("editorial_selection_version") != EDITORIAL_SELECTION_VERSION) for post in day))
            for post in day if post.get("id")
            and str(post.get("status", "pending")).lower() == "pending"}
