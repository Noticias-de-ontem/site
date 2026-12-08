import ast
import hashlib
import html
import json
import os
import re
import unicodedata
import shutil
import textwrap
from datetime import datetime, timezone
from pathlib import Path
from social_networks import networks_for_option
from urllib.parse import quote

import requests
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont


ROOT = Path(__file__).resolve().parent
SITE_DIR = ROOT / "site"
DATA_DIR = SITE_DIR / "data"
ASSETS_DIR = SITE_DIR / "assets"
POST_ASSETS_DIR = ASSETS_DIR / "posts"
BANNER_ASSETS_DIR = ASSETS_DIR / "banners"
PENDING_POSTS_FILE = ROOT / "pending_posts.json"
IMGBB_UPLOADS_FILE = ROOT / "imgbb_uploads.json"
ARQUIVO_CDXJ_DIR = ROOT / "arquivo_cdxj"
ARQUIVO_CDXJ_STATE_FILE = ROOT / "arquivo_cdxj_state.json"
SOCIAL_METRICS_FILE = ROOT / "social_metrics.json"
CDXJ_BUILDER_FILE = ROOT / "build_arquivo_cdxj_index.py"
INSTAGRAM_SCRAPER_FILE = ROOT / "scraper.py"
ICON_SOURCE = ROOT / "images" / "noticias_de_ontem_icon.png"
ICON_ASSET = "icon.png"
SITE_ASSET_VERSION = "20261206a"
SITE_FONTS = [
    "Montserrat-Regular.ttf",
    "Montserrat-Medium.ttf",
    "Montserrat-SemiBold.ttf",
    "Montserrat-Bold.ttf",
    "Montserrat-ExtraBold.ttf",
]
DEFAULT_PUBLIC_URL = "https://www.noticiasdeontem.pt/"
WHITE = (255, 255, 255)
SOURCE_CREATED_YEARS = {
    "publico.pt": 1990,
    "expresso.pt": 1973,
    "cmjornal.pt": 1979,
    "sabado.pt": 2004,
    "rtp.pt": 1957,
    "observador.pt": 2014,
    "jn.pt": 1888,
    "dn.pt": 1864,
    "sicnoticias.pt": 2001,
    "noticiasaominuto.com": 2012,
    "record.pt": 1949,
    "ojogo.pt": 1985,
    "abola.pt": 1945,
    "caras.pt": 1995,
    "flash.pt": 2003,
    "tv7dias.pt": 1987,
    "holofote.pt": 1937,
    "selfie.iol.pt": 2017,
    "lux.iol.pt": 2001,
    "nit.pt": 2014,
    "timeout.pt": 2007,
    "blitz.pt": 1984,
    "mag.sapo.pt": 2016,
    "visao.pt": 1993,
    "exameinformatica.pt": 1995,
    "activa.pt": 1991,
    "maxima.pt": 1988,
}


def load_env_defaults():
    env_path = ROOT / ".env"
    if env_path.is_file():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip("'\"")
            if key not in os.environ or os.environ[key] in ("utilizador/nome-do-space", "utilizador/noticias-de-ontem"):
                os.environ[key] = val


load_env_defaults()


def public_site_url():
    configured = clean_text(os.environ.get("SITE_PUBLIC_URL"))
    if configured:
        return configured
    return DEFAULT_PUBLIC_URL


def static_site_only():
    return str(os.environ.get("SITE_STATIC_ONLY", "")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def absolute_site_url(path=""):
    raw = str(path or "").strip()
    if raw.startswith(("http://", "https://")):
        return raw
    return f"{public_site_url().rstrip('/')}/{raw.lstrip('/')}"


def seo_block(
    title,
    description,
    canonical_path,
    structured_data,
    image_path=f"assets/{ICON_ASSET}",
    index=True,
    og_type="website",
):
    canonical = absolute_site_url(canonical_path)
    image = absolute_site_url(image_path)
    robots = (
        "index,follow,max-image-preview:large,max-snippet:-1,max-video-preview:-1"
        if index
        else "noindex,follow"
    )
    title_html = html.escape(clean_text(title), quote=True)
    description_html = html.escape(clean_text(description), quote=True)
    canonical_html = html.escape(canonical, quote=True)
    image_html = html.escape(image, quote=True)
    structured_json = json.dumps(structured_data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return "\n".join(
        [
            "    <!-- SEO:START -->",
            f"    <title>{title_html}</title>",
            f'    <meta name="description" content="{description_html}">',
            f'    <meta name="robots" content="{robots}">',
            '    <meta name="author" content="Notícias de Ontem">',
            '    <meta name="theme-color" content="#ffffff">',
            f'    <link rel="canonical" href="{canonical_html}">',
            '    <meta property="og:site_name" content="Notícias de Ontem">',
            f'    <meta property="og:type" content="{html.escape(og_type, quote=True)}">',
            '    <meta property="og:locale" content="pt_PT">',
            f'    <meta property="og:title" content="{title_html}">',
            f'    <meta property="og:description" content="{description_html}">',
            f'    <meta property="og:url" content="{canonical_html}">',
            f'    <meta property="og:image" content="{image_html}">',
            f'    <meta property="og:image:alt" content="{title_html}">',
            '    <meta name="twitter:card" content="summary_large_image">',
            f'    <meta name="twitter:title" content="{title_html}">',
            f'    <meta name="twitter:description" content="{description_html}">',
            f'    <meta name="twitter:image" content="{image_html}">',
            f'    <script type="application/ld+json" id="structured-data">{structured_json}</script>',
            "    <!-- SEO:END -->",
        ]
    )


def with_seo(html_text, block):
    return re.sub(
        r"\s*<!-- SEO:START -->.*?<!-- SEO:END -->",
        f"\n{block}",
        html_text,
        count=1,
        flags=re.DOTALL,
    )

# The Arquivo.pt site filter matches host names, not every subdomain of a
# publication. Query both the bare and www hosts, plus the few historical
# hosts that are part of the same publication, so older results are not lost.
SOURCE_SEARCH_HOST_ALIASES = {
    "publico.pt": [
        "www.publico.pt",
        "publico.pt",
        "economia.publico.pt",
        "fugas.publico.pt",
        "jornal.publico.pt",
        "lifestyle.publico.pt",
        "blogues.publico.pt",
        "desporto.publico.pt",
        "p3.publico.pt",
        "imobiliario.publico.pt",
        "lazer.publico.pt",
        "ipsilon.publico.pt",
        "inimigo.publico.pt",
        "cinecartaz.publico.pt",
        "m.publico.pt",
    ],
    "expresso.pt": [
        "www.expresso.pt",
        "expresso.pt",
        "expresso.sapo.pt",
        "economia.expresso.pt",
    ],
    "sicnoticias.pt": ["www.sicnoticias.pt", "sicnoticias.pt", "sicnoticias.sapo.pt"],
    "rtp.pt": ["www.rtp.pt", "rtp.pt", "ww1.rtp.pt", "www0.rtp.pt", "tv3.rtp.pt"],
    "dn.pt": ["www.dn.pt", "dn.pt", "150anos.dn.pt", "medialab.dn.pt"],
    "jn.pt": ["www.jn.pt", "jn.pt", "running.jn.pt"],
    "ojogo.pt": ["www.ojogo.pt", "ojogo.pt", "nonstop.ojogo.pt"],
    "abola.pt": ["www.abola.pt", "abola.pt", "m.abola.pt"],
    "caras.pt": ["www.caras.pt", "caras.pt", "caras.sapo.pt"],
}


def source_search_hosts(domain):
    aliases = SOURCE_SEARCH_HOST_ALIASES.get(domain)
    if aliases:
        return aliases
    return [f"www.{domain}", domain]


def filtered_cdxj_latest_date(default_date):
    latest = ""
    if ARQUIVO_CDXJ_DIR.exists():
        for path in ARQUIVO_CDXJ_DIR.glob("*/*.cdxj"):
            match = re.match(r"^(\d{4})$", path.parent.name)
            day_match = re.match(r"^(\d{2})-(\d{2})\.cdxj$", path.name)
            if not match or not day_match:
                continue
            candidate = f"{match.group(1)}-{day_match.group(1)}-{day_match.group(2)}"
            latest = max(latest, candidate)
    return min(latest or default_date, default_date)

NEWS_SOURCE_BRANDS = {
    "publico.pt": "publico",
    "expresso.pt": "expresso",
    "cmjornal.pt": "correio-da-manha",
    "sabado.pt": "sabado",
    "rtp.pt": "rtp",
    "observador.pt": "observador",
    "jn.pt": "jornal-de-noticias",
    "dn.pt": "diario-de-noticias",
    "sicnoticias.pt": "sic-noticias",
    "noticiasaominuto.com": "noticias-ao-minuto",
    "record.pt": "record",
    "ojogo.pt": "o-jogo",
    "abola.pt": "a-bola",
    "caras.pt": "caras",
    "flash.pt": "flash",
    "tv7dias.pt": "tv-7-dias",
    "holofote.pt": "holofote",
    "selfie.iol.pt": "selfie",
    "lux.iol.pt": "lux",
    "nit.pt": "nit",
    "timeout.pt": "time-out",
    "blitz.pt": "blitz",
    "mag.sapo.pt": "sapo-mag",
    "visao.pt": "visao",
    "exameinformatica.pt": "exame-informatica",
    "activa.pt": "activa",
    "maxima.pt": "maxima",
}

INSTAGRAM_SOURCE_BRANDS = {
    "publico.pt": "publico",
    "sicnoticias": "sic-noticias",
    "cnnportugal": "cnn-portugal",
    "rtpnoticias": "rtp",
    "correiodamanhaoficial": "correio-da-manha",
    "observador": "observador",
    "24sapo": "sapo-24",
    "epahsaiu": "epah-saiu",
    "4gnewspt": "4gnews",
    "renascenca": "renascenca",
    "jornalexpresso": "expresso",
    "hojenomundomilitar": "hoje-no-mundo-militar",
    "revista_nit": "nit",
    "revistaoriana": "revista-oriana",
}

# Perfis de Instagram que não são orgãos de comunicação (entretenimento).
INTERNET_PROFILE_HANDLES = {
    "epahsaiu",
    "hojenomundomilitar",
    "revista_nit",
    "revistaoriana",
    "deuxmoi",
    "buzzfeed",
    "buzzfeednews",
    "insider",
    "insidertech",
}

# Ano embutido no título (a IA às vezes embute-o; o site compõe "Título, em ANO").
# Nunca remover anos precedidos de 'desde', 'para', 'até', 'após', 'entre' nem deixar
# preposições/artigos pendurados no fim da frase.
LEADING_EVENT_YEAR_PATTERN = re.compile(
    r"^(?:Elei[cç][oõ]es|Mundial|Euro|Europeu|Or[cç]amento(?:\s+do\s+Estado)?)\s+(?:de\s+)?(?:19|20)\d{2}\s*[:\-–—]\s*",
    re.IGNORECASE,
)
MID_EVENT_YEAR_PATTERN = re.compile(
    r"\b(Sismo|Terramoto|Terremoto|Elei[cç][oõ]es|Copa do Mundo|Mundial|Euro|Europeu|Revolu[cç][aã]o)\s+de\s+((?:19|20)\d{2})\b",
    re.IGNORECASE,
)
PAREN_OR_COMMA_YEAR_PATTERN = re.compile(
    r"(?:[,\s]+(?:\(|\[)\s*(?:19|20)\d{2}\s*(?:\)|\])|,\s*(?:em|in|anno)?\s*(?:19|20)\d{2})\s*[.,;:!]?\s*$",
    re.IGNORECASE,
)
PREP_EVENT_YEAR_END_PATTERN = re.compile(
    r"\s+(?:em\s+[a-zçãõáéíóú]+\s+de|em|de|in|anno)\s+((?:19|20)\d{2})\s*[.,;:!]?\s*$",
    re.IGNORECASE,
)
BARE_EVENT_YEAR_END_PATTERN = re.compile(
    r"\s+((?:19|20)\d{2})\s*[.,;:!]?\s*$",
    re.IGNORECASE,
)
PROTECTED_YEAR_PREPOSITIONS = {"desde", "para", "até", "ate", "após", "apos", "entre", "contra", "rumo", "meta"}
DANGLING_TITLE_END_WORDS = {
    "de", "do", "da", "dos", "das", "em", "no", "na", "nos", "nas",
    "para", "até", "ate", "desde", "após", "apos", "com", "sem", "por",
    "pelo", "pela", "a", "o", "os", "as", "um", "uma", "e", "ou", "que",
    "como", "mais", "menos", "muito", "irão", "irá", "ira", "será", "sera",
    "começam", "começa",
}


def strip_title_year(title, original_year=""):
    title = clean_text(title)
    orig_y = clean_text(original_year)[:4]
    title = LEADING_EVENT_YEAR_PATTERN.sub("", title).strip()

    def _mid_repl(match):
        noun, y = match.group(1), match.group(2)
        if not orig_y or y == orig_y:
            return noun
        return match.group(0)

    title = MID_EVENT_YEAR_PATTERN.sub(_mid_repl, title)
    title = PAREN_OR_COMMA_YEAR_PATTERN.sub("", title).strip()

    m_prep = PREP_EVENT_YEAR_END_PATTERN.search(title)
    if m_prep:
        y = m_prep.group(1)
        candidate = title[: m_prep.start()].strip().rstrip(",;:.")
        last_word = candidate.split()[-1].lower() if candidate.split() else ""
        if candidate and last_word not in DANGLING_TITLE_END_WORDS and (not orig_y or y == orig_y):
            title = candidate

    m_bare = BARE_EVENT_YEAR_END_PATTERN.search(title)
    if m_bare:
        y = m_bare.group(1)
        candidate = title[: m_bare.start()].strip().rstrip(",;:.")
        last_word = candidate.split()[-1].lower() if candidate.split() else ""
        if (
            candidate
            and last_word not in PROTECTED_YEAR_PREPOSITIONS
            and last_word not in DANGLING_TITLE_END_WORDS
            and (not orig_y or y == orig_y)
        ):
            title = candidate

    title = title.rstrip(",;:.").strip()
    # O banner tem 4 linhas máx — títulos longos demais são truncados com
    # limitação de palavras (nunca a meio de uma palavra).
    if len(title) > 160:
        words = title[:160].split(" ")
        words.pop()
        title = " ".join(words)
    return title


def source_type_for_item(item):
    """Tipo de fonte para o chip de proveniência (badges/contexto)."""
    platform = clean_text(item.get("source_platform") or "").lower()
    if platform == "wikipedia":
        return "wikipedia"
    profile = clean_text(item.get("source_profile") or "").lower()
    domain = clean_text(item.get("domain") or "").lower()
    if domain in NEWS_SOURCE_BRANDS or profile in NEWS_SOURCE_BRANDS:
        return "newspaper"
    if profile in INTERNET_PROFILE_HANDLES or domain in INTERNET_PROFILE_HANDLES:
        return "internet_profile"
    if profile or platform == "instagram":
        # Perfis conhecidos do INSTAGRAM_SOURCE_BRANDS que não são jornais
        # (renascenca, 4gnews, sapo24… contam como jornal/rádio digital).
        if profile in INSTAGRAM_SOURCE_BRANDS or domain in INSTAGRAM_SOURCE_BRANDS:
            brand = INSTAGRAM_SOURCE_BRANDS.get(profile) or INSTAGRAM_SOURCE_BRANDS.get(domain)
            newspaper_brands = set(NEWS_SOURCE_BRANDS.values())
            return "newspaper" if brand in newspaper_brands or profile not in INTERNET_PROFILE_HANDLES else "internet_profile"
        return "internet_profile"
    return "archive"


def load_json(path, default):
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, payload):
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def load_python_literal(path, variable_name, default):
    """Read a simple list/dict constant without importing modules with side effects."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return default
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if any(isinstance(target, ast.Name) and target.id == variable_name for target in node.targets):
            try:
                return ast.literal_eval(node.value)
            except (TypeError, ValueError):
                return default
    return default


def non_negative_int(value):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def refresh_instagram_metrics(metrics):
    networks = metrics.setdefault("networks", {})
    instagram = networks.setdefault("instagram", {"followers": 0})
    manual_followers = os.environ.get("INSTAGRAM_FOLLOWERS")
    if manual_followers not in (None, ""):
        instagram["followers"] = non_negative_int(manual_followers)
        instagram["updated_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        return True

    token = os.environ.get("IG_ACCESS_TOKEN_PT") or os.environ.get("IG_ACCESS_TOKEN")
    user_id = os.environ.get("IG_USER_ID_PT") or os.environ.get("IG_USER_ID")
    if not token or not user_id:
        return False

    try:
        response = requests.get(
            f"https://graph.facebook.com/v25.0/{user_id}",
            params={"fields": "followers_count,username", "access_token": token},
            timeout=(8, 20),
        )
        response.raise_for_status()
        payload = response.json()
        if "followers_count" not in payload:
            return False
        instagram["followers"] = non_negative_int(payload.get("followers_count"))
        username = clean_text(payload.get("username"))
        if username:
            instagram["username"] = username
            instagram["profile_url"] = f"https://www.instagram.com/{username}/"
        instagram["updated_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        return True
    except (requests.RequestException, ValueError) as exc:
        print(f"[site] Nao foi possivel atualizar seguidores do Instagram: {type(exc).__name__}")
        return False


def build_project_metrics(items):
    state = load_json(ARQUIVO_CDXJ_STATE_FILE, {})
    processed = state.get("processed", {}) if isinstance(state, dict) else {}
    entries = [value for value in processed.values() if isinstance(value, dict)] if isinstance(processed, dict) else []

    indexed_news = sum(non_negative_int(entry.get("written")) for entry in entries)
    indexed_news = max(indexed_news, len(items))
    start_years = [non_negative_int(entry.get("start_year")) for entry in entries]
    end_years = [non_negative_int(entry.get("end_year")) for entry in entries]
    start_years = [year for year in start_years if year]
    end_years = [year for year in end_years if year]

    item_years = [
        non_negative_int(item.get("original_year"))
        for item in items
        if non_negative_int(item.get("original_year"))
    ]
    coverage_start = min(start_years or item_years or [1996])
    coverage_end = max(end_years or item_years or [datetime.now().year])

    news_domains = load_python_literal(CDXJ_BUILDER_FILE, "NEWS_DOMAINS", [])
    instagram_profiles = load_python_literal(INSTAGRAM_SCRAPER_FILE, "PROFILES", {})
    pt_profiles = instagram_profiles.get("pt", []) if isinstance(instagram_profiles, dict) else []
    news_brands = {NEWS_SOURCE_BRANDS.get(domain, domain) for domain in news_domains}
    instagram_brands = {INSTAGRAM_SOURCE_BRANDS.get(profile, profile) for profile in pt_profiles}
    unique_sources = news_brands | instagram_brands

    social_metrics = load_json(SOCIAL_METRICS_FILE, {"networks": {"instagram": {"followers": 0}}})
    if not isinstance(social_metrics, dict):
        social_metrics = {"networks": {"instagram": {"followers": 0}}}
    social_metrics_changed = refresh_instagram_metrics(social_metrics)
    networks = social_metrics.get("networks", {})
    if not isinstance(networks, dict):
        networks = {}
    social_followers = sum(
        non_negative_int(details.get("followers"))
        for details in networks.values()
        if isinstance(details, dict)
    )

    publication_history = social_metrics.setdefault("publications", {})
    if not isinstance(publication_history, dict):
        publication_history = {}
        social_metrics["publications"] = publication_history
    known_post_ids = {
        clean_text(post_id)
        for post_id in publication_history.get("post_ids", [])
        if clean_text(post_id)
    }
    current_published_ids = {
        clean_text(item.get("id"))
        for item in items
        if item.get("status") == "published" and clean_text(item.get("id"))
    }
    merged_post_ids = known_post_ids | current_published_ids
    previous_publication_count = non_negative_int(publication_history.get("count"))
    published_posts = max(previous_publication_count, len(merged_post_ids), len(current_published_ids))
    if merged_post_ids != known_post_ids or published_posts != previous_publication_count:
        publication_history["post_ids"] = sorted(merged_post_ids)
        publication_history["count"] = published_posts
        publication_history["updated_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        social_metrics_changed = True
    if social_metrics_changed:
        save_json(SOCIAL_METRICS_FILE, social_metrics)

    return {
        "news_covered": indexed_news,
        "coverage_start_year": coverage_start,
        "coverage_end_year": coverage_end,
        "news_sources": len(set(news_domains)) if isinstance(news_domains, list) else 0,
        "instagram_sources": len(set(pt_profiles)) if isinstance(pt_profiles, list) else 0,
        "unique_sources": len(unique_sources),
        "published_posts": published_posts,
        "social_followers": social_followers,
        "social_networks": len(networks),
        "news_source_domains": sorted(set(news_domains)) if isinstance(news_domains, list) else [],
    }


def clean_text(value):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if any(marker in text for marker in ("Ã", "Â", "â€", "â€œ", "â€\u009d")):
        try:
            repaired = text.encode("cp1252").decode("utf-8")
            text = re.sub(r"\s+", " ", repaired).strip()
        except Exception:
            pass
    return text


def strip_social_disclaimer(value):
    text = str(value or "")
    patterns = [
        r"Este post apenas tem o objetivo de relembrar acontecimentos passados da hist[oó]ria nunca representando acontecimentos atuais\.?:?",
        r"Esta not[ií]cia [eé] de \d{4}\.?",
        r"🔗?\s*L[eê] a not[ií]cia completa no link na descri[cç][aã]o do perfil\.?:?",
        r"🔗?\s*L[eê] a not[ií]cia completa no link da bio\.?:?",
        r"🔗?\s*L[eê] a not[ií]cia completa no link do sobre do perfil\.?:?",
        r"🔗?\s*L[eê] mais no link da bio\.?:?",
    ]
    for pattern in patterns:
        text = re.sub(pattern, "", text, flags=re.IGNORECASE)
    return clean_text(text)


def strip_hashtags(value):
    text = re.sub(r"#\w+", "", str(value or ""))
    return clean_text(text)


def slugify(value):
    text = clean_text(value).lower()
    text = re.sub(r"[^a-z0-9\-_\s]", "", text)
    text = re.sub(r"\s+", "-", text).strip("-")
    return text[:90] or "post"


def news_page_id(item):
    identity = clean_text(
        item.get("original_url")
        or item.get("source_url")
        or item.get("instagram_url")
        or item.get("id")
        or f"{item.get('date', '')}|{item.get('title', '')}"
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return f"noticia-{digest}"


def _fold_to_ascii(value):
    text = clean_text(value).lower()
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(char for char in normalized if not unicodedata.combining(char))


_EN_CATEGORY_MAP = {
    "economia": "economy",
    "sociedade": "society",
    "politica": "politics",
    "mundial": "world",
    "mundo": "world",
    "educacao": "education",
    "justica": "justice",
    "cultura": "culture",
    "saude": "health",
    "desporto": "sports",
    "ciencia": "science",
    "tecnologia": "technology",
    "historia": "history",
    "atualidade": "news",
}


def english_category(value):
    """Categoria EN estável para slugs de rotas EN e dados estruturados."""
    folded = _fold_to_ascii(value)
    return _EN_CATEGORY_MAP.get(folded, folded or "news")


def news_url_path(item, taken_paths=None):
    """URL limpo estilo jornal: /noticia/AAAA/MM/DD/slug-do-título-d8/.

    Usa a DATA DE PUBLICAÇÃO (o post parece notícia de hoje — o ano original
    revela-se dentro da página) e o slug completo do título, com sufixo curto
    determinístico (os 8 primeiros caracteres do digest do page_id) para
    desambiguar títulos repetidos.
    """
    category_slug = re.sub(
        r"[^a-z0-9-]+", "-",
        _fold_to_ascii(item.get("category") or "atualidade"),
    ).strip("-").lower() or "atualidade"
    title_slug = re.sub(r"[^a-z0-9-]+", "-", _fold_to_ascii(item.get("title") or "")).strip("-")
    title_slug = re.sub(r"-{2,}", "-", title_slug).strip("-") or "noticia"
    words = title_slug.split("-")
    base = "-".join(words[:6])
    path = f"noticia/{category_slug}/{base}"
    if taken_paths is not None:
        candidate = path
        word_count = min(6, len(words))
        while candidate in taken_paths and word_count < len(words):
            word_count += 1
            candidate = f"noticia/{category_slug}/{'-'.join(words[:word_count])}"
        if candidate in taken_paths:
            candidate = f"{path}-{(clean_text(item.get('page_id')) or 'x')[:8]}"
        taken_paths.add(candidate)
        return candidate
    return path


WAYBACK_BUILD_CACHE_FILE = ROOT / "wayback_resolucao_cache.json"
_wayback_build_cache = None


def _load_wayback_build_cache():
    global _wayback_build_cache
    if _wayback_build_cache is None:
        try:
            data = json.loads(WAYBACK_BUILD_CACHE_FILE.read_text(encoding="utf-8"))
            _wayback_build_cache = data if isinstance(data, dict) else {}
        except Exception:
            _wayback_build_cache = {}
    return _wayback_build_cache


def _save_wayback_build_cache():
    try:
        WAYBACK_BUILD_CACHE_FILE.write_text(
            json.dumps(_wayback_build_cache or {}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
    except Exception:
        pass


def resolve_wayback_for_build(title, year, fallback_url=""):
    """Resolve a captura wayback de uma notícia durante o build.

    Ordem: URL de fallback (CDX) → procura por título. Cache em ficheiro
    para rebuilds instantâneos. Devolve "" quando não existe captura —
    nesses casos a notícia mantém a sua fonte original (nunca um link de
    pesquisa).
    """
    global _wayback_build_cache
    cache = _load_wayback_build_cache()
    key = f"{(title or '').lower().strip()}|{year}"
    if key in cache:
        return cache[key]
    result = ""
    try:
        from pregenerator import resolve_wayback_capture, resolve_wayback_by_title

        if fallback_url and fallback_url.startswith(("http://", "https://")) and "/wayback/" not in fallback_url:
            result = resolve_wayback_capture(fallback_url, str(year), title=title)
        if not result:
            result = resolve_wayback_by_title(title, str(year))
    except Exception:
        result = ""
    cache[key] = result
    _save_wayback_build_cache()
    return result


def _is_placeholder_source_url(source_url):
    text = clean_text(source_url).lower()
    if not text:
        return True
    if "wikipedia.org" in text or "wikimedia.org" in text:
        return True
    if "/wayback/20240101000000" in text or "/wayback/20250101000000" in text:
        return True
    return False


def arquivo_screenshot_url(source_url):
    source_url = clean_text(source_url)
    if not source_url or _is_placeholder_source_url(source_url):
        return ""
    if "arquivo.pt/wayback/" not in source_url and "arquivo.pt/noFrame/replay/" not in source_url:
        return ""
    replay_url = source_url.replace("/wayback/", "/noFrame/replay/")
    return f"https://arquivo.pt/screenshot/?url={quote(replay_url, safe='')}"


def has_enduring_editorial_value(item):
    text = clean_text(f"{item.get('title', '')} {item.get('summary', '')}").lower()
    anniversary_patterns = [
        r"\bparab[eé]ns\b",
        r"\b(?:celebra|celebram|comemora|comemoram|assinala|assinalam)\b.{0,90}\b\d{1,3}\s+anos\b",
        r"\b\d{1,3}[.ºoª\s]*(?:anivers[aá]rio|anos de exist[eê]ncia)\b",
    ]
    if not any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in anniversary_patterns):
        return True
    substantive_markers = (
        "inaugura", "lança", "lanca", "estreia", "concerto", "exposição", "exposicao",
        "vence", "recorde", "descoberta", "eleição", "eleicao", "acordo", "lei", "reforma",
        "investigação", "investigacao", "campeonato", "festival", "filme", "álbum", "album",
    )
    return any(marker in text for marker in substantive_markers)


def ensure_dirs():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    POST_ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    BANNER_ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    (ASSETS_DIR / "snapshots").mkdir(parents=True, exist_ok=True)
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    fonts_dir = ASSETS_DIR / "fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)
    for font_name in SITE_FONTS:
        source_font = ROOT / "images" / "montserrat" / font_name
        if source_font.exists():
            shutil.copyfile(source_font, fonts_dir / font_name)
    ofl_license = ROOT / "images" / "montserrat" / "OFL.txt"
    if ofl_license.exists():
        shutil.copyfile(ofl_license, fonts_dir / "OFL.txt")


def copy_site_image(source_path, fallback_name):
    if not source_path:
        return ""
    normalized = str(source_path).replace("/", os.sep)
    path = ROOT / normalized
    if not path.exists():
        return source_path if source_path.startswith(("http://", "https://")) else ""
    target_name = f"{slugify(Path(fallback_name).stem)}{path.suffix.lower() or '.jpg'}"
    target = POST_ASSETS_DIR / target_name
    shutil.copyfile(path, target)
    return f"assets/posts/{target.name}"


def local_source_path(source_path):
    if not source_path:
        return None
    raw = str(source_path).replace("\\", "/")
    p = Path(raw)
    if p.is_file():
        return p
    cand = ROOT / raw
    if cand.is_file():
        return cand
    if "images/" in raw:
        rel = raw[raw.index("images/"):]
        cand = ROOT / rel
        if cand.is_file():
            return cand
    normalized = str(source_path).replace("/", os.sep).replace("\\", os.sep)
    path = ROOT / normalized
    return path if path.exists() else None


def load_font(weight="regular", size=48):
    file_name = "Montserrat-Bold.ttf" if weight == "bold" else "Montserrat-Regular.ttf"
    path = ROOT / "images" / "montserrat" / file_name
    try:
        return ImageFont.truetype(str(path), size=size)
    except Exception:
        return ImageFont.load_default()


def smart_image_focus(image):
    """Ponto focal (x, y) por deteção de rostos; centro-superior como fallback."""
    try:
        import cv2  # noqa: F401

        gray = cv2.cvtColor(np.array(image.convert("RGB")), cv2.COLOR_RGB2GRAY)
        gray = cv2.equalizeHist(gray)
        detector = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        faces = detector.detectMultiScale(gray, scaleFactor=1.08, minNeighbors=4, minSize=(56, 56))
        if len(faces) == 0:
            return 0.5, 0.3
        weights = [w * h for (x, y, w, h) in faces]
        total = sum(weights) or 1
        center_x = sum((x + w / 2) * weight for (x, y, w, h), weight in zip(faces, weights)) / total / image.width
        center_y = sum((y + h / 2) * weight for (x, y, w, h), weight in zip(faces, weights)) / total / image.height
        return min(max(center_x, 0.0), 1.0), min(max(center_y - 0.12, 0.0), 1.0)
    except Exception:
        return 0.5, 0.3


def cover_image(image, size, focus_y=0.5, focus_x=0.5):
    image = image.convert("RGB")
    target_w, target_h = size
    src_w, src_h = image.size
    scale = max(target_w / src_w, target_h / src_h)
    resized = image.resize((int(src_w * scale), int(src_h * scale)), Image.LANCZOS)
    left = int(max(resized.width - target_w, 0) * min(max(focus_x, 0.0), 1.0))
    max_top = max(resized.height - target_h, 0)
    top = int(max_top * min(max(focus_y, 0.0), 1.0))
    return resized.crop((left, top, left + target_w, top + target_h))


def draw_wrapped_text(draw, xy, text, font, fill, max_width, line_gap=8, max_lines=4):
    words = clean_text(text).split()
    lines = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if draw.textbbox((0, 0), candidate, font=font)[2] <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
        if len(lines) >= max_lines:
            break
    if current and len(lines) < max_lines:
        lines.append(current)
    if len(lines) == max_lines and len(" ".join(lines).split()) < len(words):
        lines[-1] = lines[-1].rstrip(" .") + "..."

    x, y = xy
    for line in lines:
        draw.text((x, y), line, font=font, fill=fill)
        y += draw.textbbox((0, 0), line, font=font)[3] + line_gap
    return y


def banner_focus_from_analysis(analysis, src_w, src_h, target_w, target_h):
    """Converte a análise Gemini no foco do recorte do banner.

    O ponto pedido ao Gemini indica o centro da região a manter; a janela é
    depois ajustada para que a cara principal fique inteira, com ar acima da
    cabeça, mesmo em recortes largos.
    """
    if not analysis:
        return None
    point = analysis.get("banner_focus")
    if not isinstance(point, (list, tuple)) or len(point) != 2:
        return None
    try:
        focus_x, focus_y = float(point[0]), float(point[1])
    except (TypeError, ValueError):
        return None
    scale = max(target_w / src_w, target_h / src_h)
    resized_h = src_h * scale
    max_top = max(resized_h - target_h, 0)
    if max_top <= 0:
        return min(max(focus_x, 0.0), 1.0), min(max(focus_y, 0.0), 1.0)
    window_top = max_top * min(max(focus_y, 0.0), 1.0)

    faces = [face for face in (analysis.get("faces") or []) if isinstance(face, (list, tuple)) and len(face) >= 2]
    if faces:
        def face_area(face):
            width = face[2] if len(face) >= 3 else 0.12
            height = face[3] if len(face) >= 4 else 0.16
            try:
                return float(width) * float(height)
            except (TypeError, ValueError):
                return 0.0

        main = max(faces, key=face_area)
        cy = float(main[1])
        fh = float(main[3]) if len(main) >= 4 else 0.16
        face_top = (cy - fh / 2) * resized_h
        face_bottom = (cy + fh / 2) * resized_h
        headroom = fh * resized_h * 0.45
        footroom = fh * resized_h * 0.30
        lowest = max(0.0, face_bottom + footroom - target_h)
        highest = min(float(max_top), face_top - headroom)
        if lowest <= highest:
            window_top = min(max(window_top, lowest), highest)
        else:
            centered = (face_top + face_bottom) / 2 - target_h / 2
            window_top = min(max(centered, 0.0), float(max_top))

    return min(max(focus_x, 0.0), 1.0), min(max(window_top / max_top, 0.0), 1.0)


def create_banner_image(source_path, fallback_name, title, category, year, sharp=False, analysis=None):
    del title, category, year
    source = source_path if source_path and source_path.exists() else ICON_SOURCE
    if not source.exists():
        return ""

    target = BANNER_ASSETS_DIR / f"{slugify(fallback_name)}-banner.jpg"
    canvas_w, canvas_h = 1600, 700
    try:
        source_image = Image.open(source)
        # Banner do carrossel/hero: fotografia limpa, sem texto, com o
        # enquadramento escolhido pela análise Gemini (ou deteção de caras).
        # Sem foto de fundo, cai-se para a capa desfocada como textura.
        focus = None
        if analysis and analysis.get("banner_suitable"):
            focus = banner_focus_from_analysis(analysis, source_image.width, source_image.height, canvas_w, canvas_h)
        if focus:
            focus_x, focus_y = focus
        elif sharp:
            focus_x, focus_y = smart_image_focus(source_image)
        else:
            focus_x, focus_y = (0.5, 0.3)
        image_area = cover_image(source_image, (canvas_w, canvas_h), focus_y=focus_y, focus_x=focus_x)
    except Exception:
        return ""

    if sharp:
        canvas = image_area.convert("RGB")
    else:
        softened = image_area.filter(ImageFilter.GaussianBlur(radius=22))
        overlay = Image.new("RGBA", (canvas_w, canvas_h), (0, 65, 106, 54))
        canvas = Image.alpha_composite(softened.convert("RGBA"), overlay).convert("RGB")
    canvas.save(target, quality=88, optimize=True)
    return f"assets/banners/{target.name}"


def selected_option(post):
    options = post.get("options") if isinstance(post.get("options"), list) else []
    if not options:
        return {}
    try:
        idx = int(post.get("selected_option", 0) or 0)
    except Exception:
        idx = 0
    if idx < 0 or idx >= len(options):
        idx = 0
    return options[idx] if isinstance(options[idx], dict) else {}


def build_registry_lookup(records):
    by_post_id = {}
    for record in records:
        post_id = clean_text(record.get("post_id"))
        if post_id:
            by_post_id[post_id] = record
    return by_post_id


def resolve_background_source(post_id, option, post=None):
    """Encontra a foto de fundo limpa (sem texto) a partir da opção ou dos espelhos locais."""
    candidates = [
        option.get("local_background_path"),
        post.get("manual_background_url") if isinstance(post, dict) else "",
    ]
    pid = clean_text(post_id)
    if pid:
        for ext in ("jpg", "jpeg", "png", "webp"):
            candidates.append(f"site/images/backgrounds/{pid}-bg.{ext}")
            candidates.append(f"images/backgrounds/{pid}-fundo.{ext}")
        if pid.startswith("pt_"):
            en_pid = f"en_{pid[3:]}"
            for ext in ("jpg", "jpeg", "png", "webp"):
                candidates.append(f"site/images/backgrounds/{en_pid}-bg.{ext}")
                candidates.append(f"images/backgrounds/{en_pid}-fundo.{ext}")
    for raw in candidates:
        found = local_source_path(raw)
        if found is not None:
            return found
    return None


def resolve_local_approved_card(post_id, option):
    """Fallback local para a capa aprovada apenas quando não há fotografia de fundo limpa."""
    pid = clean_text(post_id)
    if pid:
        for ext in ("jpg", "jpeg", "png", "webp"):
            cand = ROOT / "site" / "images" / "approved" / f"{pid}.{ext}"
            if cand.is_file():
                return cand
    return local_source_path(option.get("local_image_path"))


def _is_valid_local_snapshot(snapshot_path):
    if not snapshot_path.is_file() or snapshot_path.stat().st_size <= 1024:
        return False
    try:
        from scripts.collect_snapshots import is_valid_snapshot_bytes
        return is_valid_snapshot_bytes(snapshot_path.read_bytes())
    except Exception:
        return True


def post_to_site_item(post, registry_by_post_id):
    option = selected_option(post)
    if not option:
        return None

    post_id = clean_text(post.get("id"))
    registry_record = registry_by_post_id.get(post_id, {})
    title = clean_text(option.get("title"))
    if not title:
        return None

    # O resumo público é a frase em português desenhada para a capa; o
    # "summary" interno da IA é apenas para revisão (pode vir em inglês).
    summary = strip_hashtags(
        option.get("overlay_description")
        or option.get("caption")
        or option.get("summary")
    )
    # A foto de fundo original (sem texto nem logótipos) alimenta os cartões e a página da
    # notícia, tal como nos sites de jornalismo; a capa com texto é estritamente para o Instagram.
    background_local = resolve_background_source(post_id, option, post=post)
    card_source = background_local
    image = copy_site_image(card_source, f"{post.get('date', '')}-{post.get('slot', '')}-{title}") if card_source else ""
    if not image:
        approved_local = resolve_local_approved_card(post_id, option)
        if approved_local:
            image = copy_site_image(approved_local, f"{post.get('date', '')}-{post.get('slot', '')}-{post_id}")
    if not image:
        image = clean_text(option.get("image_url") or registry_record.get("image_url"))

    status = clean_text(post.get("status") or "pending").lower()
    original_year = clean_text(option.get("year"))
    publish_date = clean_text(post.get("date"))
    category = clean_text(option.get("category") or "Atualidade")
    # A análise Gemini escolhe o enquadramento do banner e avalia se a foto
    # serve tanto para o recorte largo do carrossel como para o cartão 4:5.
    # Sem chave/cache o site continua com os critérios locais (OpenCV).
    photo_analysis = None
    if background_local:
        try:
            from gemini_vision import analyze_photo

            photo_analysis = analyze_photo(
                background_local,
                news_title=f"{title} {category}".strip(),
            )
        except Exception:
            photo_analysis = None
    banner_image = create_banner_image(
        background_local,
        f"{publish_date}-{post.get('slot', '')}-{title}",
        title,
        category,
        original_year,
        sharp=bool(background_local),
        analysis=photo_analysis,
    ) if background_local else ""
    banner_ready = bool(
        background_local
        and photo_analysis
        and photo_analysis.get("banner_suitable")
        and photo_analysis.get("cover_suitable")
        and photo_analysis.get("relevant", True)
        and not photo_analysis.get("embedded_text")
    )
    # Ligação da notícia preservada: a URL do artigo tem prioridade. A origem
    # da foto de fundo só serve se for do mesmo ano da notícia; caso contrário
    # cai para a pesquisa do título no índice preservado.
    photo_source = clean_text(
        option.get("background_source_url")
        or option.get("source_url")
        or post.get("source_url")
    )
    source_url = clean_text(option.get("article_url") or "")
    if not source_url:
        capture_year = re.search(r"wayback/(\d{4})", photo_source)
        if capture_year and capture_year.group(1) == clean_text(original_year):
            source_url = photo_source
    if not source_url and photo_source.startswith(("http://", "https://")):
        # Captura do arquivo.pt para o URL original (sem links de pesquisa).
        resolved = resolve_wayback_for_build(title, original_year, fallback_url=photo_source)
        if resolved:
            source_url = resolved
    if not source_url:
        resolved = resolve_wayback_for_build(title, original_year)
        if resolved:
            source_url = resolved
    # Sem captura e sem fonte original: fica sem URL (nunca link de pesquisa).
    instagram_url = clean_text(
        post.get("instagram_url")
        or option.get("instagram_url")
        or registry_record.get("instagram_url")
        or registry_record.get("permalink")
    )
    instagram_id = clean_text(post.get("instagram_id") or registry_record.get("instagram_id"))
    facebook_url = clean_text(
        post.get("facebook_url")
        or option.get("facebook_url")
        or registry_record.get("facebook_url")
    )
    facebook_id = clean_text(post.get("facebook_id") or registry_record.get("facebook_id"))
    # Título sem ano embutido (o site compõe "Título, em ANO" no UI).
    title = strip_title_year(title, original_year)
    if not title:
        return None
    # Texto da página da notícia: artigo longo gerado por nível (200-800
    # palavras); sem artigo, cai para a descrição da capa.
    body = strip_hashtags(strip_social_disclaimer(option.get("body") or ""))
    if not body:
        body = strip_hashtags(strip_social_disclaimer(option.get("overlay_description") or option.get("description") or ""))
        if body and body == clean_text(option.get("summary") or ""):
            body = ""
    body_en = strip_hashtags(strip_social_disclaimer(option.get("body_en") or ""))
    caption = strip_hashtags(option.get("caption") or "")
    relevance = option.get("relevance") if isinstance(option.get("relevance"), dict) else {}
    if not relevance or not relevance.get("level"):
        try:
            import historical_relevance
            relevance = historical_relevance.default_relevance(lang=clean_text(post.get("lang") or "pt"), level=4)
        except Exception:
            relevance = {"level": 4, "scores": {}, "weighted_score": 40.0, "justification": ""}
    item = {
        "id": post_id,
        "lang": clean_text(post.get("lang") or "pt"),
        "date": publish_date,
        "slot": post.get("slot", 0),
        "status": status,
        "published_at": clean_text(post.get("published_at") or registry_record.get("published_at") or ""),
        "category": category,
        "title": title,
        "title_en": clean_text(option.get("title_en")),
        "summary": summary,
        "summary_en": clean_text(option.get("summary_en")),
        "original_year": original_year,
        "image": image,
        "banner_image": banner_image,
        "body": body,
        "body_en": body_en,
        "caption": caption,
        "source_url": source_url,
        "source_profile": clean_text(post.get("source_profile") or option.get("source_profile")),
        "source_platform": clean_text(option.get("source_platform")),
        "instagram_url": instagram_url,
        "instagram_id": instagram_id,
        "facebook_url": facebook_url,
        "facebook_id": facebook_id,
        "archive_credit": "Arquivo.pt",
        # Foto real validada para banner + cartão (usada na rotação do carrossel).
        "banner_ready": banner_ready,
        # Os badges no site devem ser sempre instagram e facebook nesta ordem:
        "networks": ["instagram", "facebook"],
        # Ponto focal da capa (análise Gemini) para object-position no site.
        "cover_focus": (photo_analysis or {}).get("cover_focus"),
        "network_posts": {
            **({"instagram": instagram_url} if instagram_url else {}),
            **({"facebook": facebook_url} if facebook_url else {}),
            **(post.get("network_posts") or {}),
        },
        # Relevância histórica (níveis calculados em historical_relevance.py).
        "relevance_level": relevance.get("level"),
        "relevance_scores": relevance.get("scores") or {},
        "relevance_weighted": relevance.get("weighted_score"),
        "relevance_justification": relevance.get("justification") or "",
    }
    item["source_type"] = source_type_for_item(item)
    item["url_path"] = news_url_path(item)
    item["page_id"] = news_page_id(item)
    # A página da notícia usa o banner já enquadrado (1600×700, sem texto);
    # a capa 4:5 com texto fica reservada ao Instagram.
    item["detail_image"] = banner_image or image or arquivo_screenshot_url(source_url)
    # Snapshot da página preservada da própria notícia (a ligação já garante
    # o contexto certo; sem origem utilizável não há snapshot).
    snapshot_local = ASSETS_DIR / "snapshots" / f"{item['page_id']}.jpg"
    item["snapshot_url"] = (
        f"assets/snapshots/{snapshot_local.name}"
        if _is_valid_local_snapshot(snapshot_local)
        else arquivo_screenshot_url(source_url)
    )
    return item


def build_calendar_payload(items):
    dates = sorted({item.get("date") for item in items if item.get("date")})
    event_days = build_event_recommendations()
    # Índice diário de relevância (CDXJ + IA) sobrepõe-se à Wikipédia.
    daily_index = build_daily_index_recommendations()
    for month_day, entries in daily_index.items():
        if entries:
            event_days[month_day] = entries
    event_dates = sorted({
        entry["event_date"]
        for entries in event_days.values()
        for entry in entries
        if re.match(r"^\d{4}-\d{2}-\d{2}$", entry["event_date"] or "")
    })
    all_dates = sorted(set(dates) | set(event_dates))
    return {
        "post_dates": all_dates,
        "post_years": sorted({int(date[:4]) for date in all_dates if re.match(r"^\d{4}-\d{2}-\d{2}$", date)}),
        "recommendations_by_day": event_days,
        "recommendations_mode": "static_posts_only" if static_site_only() else "dynamic_api",
        "target_total_per_day": 25,
        "top_instagram_posts": 4,
    }


CAROUSEL_STATE_FILE = ROOT / "carrossel_estado.json"
CAROUSEL_SIZE = 10
CAROUSEL_TENURE_DAYS = 8
CAROUSEL_COOLDOWN_DAYS = 30
EVENTS_INDEX_FILE = ROOT / "data" / "eventos_por_dia.json"
DAILY_INDEX_DIR = ROOT / "indice_diario"


def _parse_iso_datetime(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def build_daily_index_recommendations():
    """Converte indice_diario/YYYY/MM-DD.json em recomendações por mês-dia.

    O índice diário (candidatos do CDXJ pontuados pela IA) dá conteúdo
    real do Arquivo.pt para o calendário, com badges de relevância.
    """
    if not DAILY_INDEX_DIR.is_dir():
        return {}
    by_day = {}
    for index_file in sorted(DAILY_INDEX_DIR.glob("*.json")):
        # Ficheiro é MM-DD.json dentro de pasta por ano ou MM-DD.json flat
        stem = index_file.stem
        if re.match(r"^\d{2}-\d{2}$", stem):
            month_day = stem
        else:
            continue
        data = load_json(index_file, {})
        entries = data.get("entries") if isinstance(data, dict) else data
        if not isinstance(entries, list):
            continue
        normalized = []
        for entry in entries:
            if not isinstance(entry, dict) or not clean_text(entry.get("title")):
                continue
            page_id = f"diario-{hashlib.sha256(f'{month_day}|{entry.get(chr(116)+chr(105)+chr(116)+chr(108)+chr(101), chr(63))}'.encode('utf-8')).hexdigest()[:24]}"
            normalized.append({
                "page_id": page_id,
                "title": clean_text(entry.get("title")),
                "original_year": clean_text(entry.get("original_year")) or month_day[:4],
                "date": clean_text(entry.get("date")) or f"{month_day[:4]}-{month_day}",
                "event_date": clean_text(entry.get("date")) or f"{month_day[:4]}-{month_day}",
                "domain": clean_text(entry.get("source_domain")) or "arquivo.pt",
                "source_type": "archive",
                "source_url": clean_text(entry.get("source_url")),
                "relevance_level": int(entry.get("relevance_level") or 4),
                "summary": clean_text(entry.get("summary")),
            })
        if normalized:
            by_day[month_day] = normalized
    return by_day


def select_carousel_with_tenure(items, limit=CAROUSEL_SIZE, now=None):
    """Carrossel com tempo de permanência.

    Cada notícia entra por ordem de prioridade (nível de badge, banner pronta,
    data) e fica CAROUSEL_TENURE_DAYS dias; expiradas são substituídas pelas
    melhores candidatas que não tenham saído há menos de CAROUSEL_COOLDOWN_DAYS.
    A substituída NÃO é apagada do site — sai apenas do carrossel. O estado
    (carrossel_estado.json) torna a rotação determinística entre builds.
    """
    now = now or datetime.now(timezone.utc)
    candidates = select_carousel_items(items, limit=len(items))
    state_data = load_json(CAROUSEL_STATE_FILE, {})
    active = dict(state_data.get("active") or {})
    retired = dict(state_data.get("retired") or {})
    candidate_ids = {clean_text(item.get("page_id")) for item in candidates}

    # Expirar membros que passaram o tempo de permanência ou que já não são candidatos válidos (ex.: nível 4 ou 5).
    for page_id in list(active.keys()):
        if page_id not in candidate_ids:
            del active[page_id]
            continue
        entered = _parse_iso_datetime(active[page_id])
        if entered and (now - entered).days > CAROUSEL_TENURE_DAYS:
            retired[page_id] = now.isoformat()
            del active[page_id]
    # Limpar reformados cujo arrefecimento já passou.
    for page_id in list(retired.keys()):
        retired_at = _parse_iso_datetime(retired[page_id])
        if retired_at and (now - retired_at).days >= CAROUSEL_COOLDOWN_DAYS:
            del retired[page_id]

    chosen = [item for item in candidates if clean_text(item.get("page_id")) in active]
    for item in candidates:
        if len(chosen) >= limit:
            break
        page_id = clean_text(item.get("page_id"))
        if page_id in active or page_id in retired:
            continue
        active[page_id] = now.isoformat()
        chosen.append(item)
    # Sem candidatas novas suficientes: readmitir os reformados mais antigos.
    if len(chosen) < limit:
        for page_id, retired_at in sorted(retired.items(), key=lambda entry: entry[1]):
            item = next(
                (candidate for candidate in candidates if clean_text(candidate.get("page_id")) == page_id),
                None,
            )
            if item:
                active[page_id] = now.isoformat()
                del retired[page_id]
                chosen.append(item)
                if len(chosen) >= limit:
                    break
    chosen_ids = {clean_text(item.get("page_id")) for item in chosen}
    active = {page_id: entered for page_id, entered in active.items() if page_id in candidate_ids or page_id in chosen_ids}
    save_json(CAROUSEL_STATE_FILE, {"active": active, "retired": retired, "updated_at": now.isoformat()})
    return chosen[:limit]


def build_event_recommendations():
    """Converte data/eventos_por_dia.json em recomendações por mês-dia.

    O índice (Wikipedia "on this day" pontuado, gerado por popular_site.py
    --com-eventos) dá conteúdo ao calendário para os 365 dias mesmo sem posts.
    """
    events = load_json(EVENTS_INDEX_FILE, {})
    if not isinstance(events, dict) or not events:
        return {}
    by_day = {}
    for month_day, entries in events.items():
        if not re.match(r"^\d{2}-\d{2}$", str(month_day)):
            continue
        normalized = []
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict) or not clean_text(entry.get("title")):
                continue
            year = clean_text(entry.get("year"))
            title = clean_text(entry.get("title"))
            event_date = clean_text(entry.get("event_date")) or (
                f"{year}-{month_day}" if re.match(r"^\d{4}$", year) else ""
            )
            digest = hashlib.sha256(f"{month_day}|{year}|{title}".encode("utf-8")).hexdigest()[:24]
            normalized.append({
                "page_id": f"evento-{digest}",
                "title": title,
                "original_year": year,
                "date": event_date,
                "event_date": event_date,
                "domain": "wikipedia",
                "source_type": "wikipedia",
                "source_url": clean_text(entry.get("source_url")),
                "relevance_level": int(entry.get("relevance_level") or 4),
                "summary": clean_text(entry.get("summary")),
            })
        if normalized:
            by_day[month_day] = normalized
    return by_day


def select_carousel_items(items, limit=10):
    """Rotação do carrossel: só entram notícias de alta relevância (Nível 1 e 2;
    máximo Nível 3 se necessário) cujas fotos funcionam bem nos dois formatos
    (banner largo do hero e cartão 4:5), sem repetir a mesma fotografia.
    Ordenadas estritamente por relevância histórica (nível e pontuação ponderada)."""

    def banner_key(item):
        return str(item.get("banner_image") or "").split("?")[0]

    # Ordenar candidatos prioritariamente por nível de relevância histórica (1 antes de 2, etc.)
    # e depois pela pontuação ponderada decrescente.
    valid_candidates = [
        item for item in items
        if int(item.get("relevance_level") or 5) <= 3 and has_enduring_editorial_value(item)
    ]
    top_tier = [item for item in valid_candidates if int(item.get("relevance_level") or 5) <= 2]
    candidates = top_tier if len(top_tier) >= 5 else valid_candidates
    candidates = sorted(
        candidates,
        key=lambda x: (int(x.get("relevance_level") or 5), -float(x.get("relevance_weighted") or 0)),
    )

    chosen = []
    chosen_ids = set()
    used_banners = set()
    used_keys = set()

    def diversity_key(item):
        return (
            clean_text(item.get("source_profile") or item.get("domain") or ""),
            clean_text(item.get("original_year")),
        )

    def take(item):
        chosen.append(item)
        chosen_ids.add(id(item))
        used_banners.add(banner_key(item))
        used_keys.add(diversity_key(item))

    # 1ª passada: foto própria validada (banner_ready) + diversidade fonte+ano.
    for item in candidates:
        if len(chosen) >= limit:
            break
        if not item.get("banner_ready"):
            continue
        key = diversity_key(item)
        if key in used_keys or banner_key(item) in used_banners:
            continue
        take(item)
    # 2ª passada: foto própria validada (banner_ready), relaxando ano/fonte para preencher com alta qualidade.
    for item in candidates:
        if len(chosen) >= limit:
            break
        if id(item) in chosen_ids:
            continue
        if not item.get("banner_ready"):
            continue
        if banner_key(item) in used_banners:
            continue
        take(item)
    # 3ª passada: foto distinta mas não validada por IA, mantendo diversidade.
    for item in candidates:
        if len(chosen) >= limit:
            break
        if id(item) in chosen_ids:
            continue
        key = diversity_key(item)
        if key in used_keys or banner_key(item) in used_banners:
            continue
        take(item)
    # 4ª passada: preencher as vagas restantes dos candidatos por ordem de relevância.
    for item in candidates:
        if len(chosen) >= limit:
            break
        if id(item) in chosen_ids:
            continue
        if banner_key(item) in used_banners:
            continue
        take(item)
    return chosen


def build_payload():
    ensure_dirs()
    if ICON_SOURCE.exists():
        shutil.copyfile(ICON_SOURCE, ASSETS_DIR / ICON_ASSET)

    pending_posts = load_json(PENDING_POSTS_FILE, [])
    registry = load_json(IMGBB_UPLOADS_FILE, [])
    registry_by_post_id = build_registry_lookup(registry if isinstance(registry, list) else [])

    include_unpublished = str(os.environ.get("SITE_INCLUDE_UNPUBLISHED", "")).strip().lower() in {"1", "true", "yes"}

    # Separar posts EN para merge com PT (evitar cards duplicados no site)
    all_posts = pending_posts if isinstance(pending_posts, list) else []
    en_posts_by_key = {}
    for post in all_posts:
        pid = clean_text(post.get("id") or "")
        if pid.startswith("en_"):
            en_posts_by_key[pid[3:]] = post  # key = "2026-11-02_1"

    # GARANTIA DE PARIDADE EN: todo post PT publicado tem obrigatoriamente
    # uma entrada EN correspondente (apenas no site, sem redes sociais).
    # Isto evita que posts fiquem sem versao EN no futuro.
    def _ensure_en_entry(pt_post):
        pt_key = clean_text(pt_post.get("id") or "")
        if not pt_key.startswith("pt_"):
            return
        pt_short = pt_key[3:]
        if pt_short in en_posts_by_key:
            return
        date_str = str(pt_post.get("date") or "")
        slot = pt_post.get("slot", 1)
        en_id = f"en_{date_str}_{slot}"
        # Evitar criar duplicatas se ja existir uma entrada EN com esse id na lista
        if any(str(p.get("id") or "") == en_id for p in all_posts):
            return
        opts = pt_post.get("options") or []
        idx = pt_post.get("selected_option", 0)
        pt_opt = opts[idx] if isinstance(idx, int) and 0 <= idx < len(opts) else (opts[0] if opts else {})
        en_entry = {
            "id": en_id,
            "date": pt_post.get("date"),
            "slot": slot,
            "lang": "en",
            "selected_option": 0,
            "layout_override": "",
            "theme_suggestion": "",
            "manual_background_url": pt_post.get("manual_background_url", ""),
            "review_action": "",
            "review_note": "Entrada EN gerada automaticamente por garantia de paridade (site apenas, sem redes sociais).",
            "status": pt_post.get("status", "published"),
            "generated_month": pt_post.get("generated_month", ""),
            "external_suggestions": [],
            "options": [{
                "year": pt_opt.get("year", ""),
                "category": english_category(pt_opt.get("category", "NEWS")),
                "editorial_tier": pt_opt.get("editorial_tier", "medium"),
                "title": str(pt_opt.get("title_en") or ""),
                "highlight_text": pt_opt.get("highlight_text", ""),
                "overlay_description": pt_opt.get("overlay_description", ""),
                "image_theme": pt_opt.get("image_theme", ""),
                "layout_preference": "",
                "breaking_candidate": False,
                "conditional_trigger": "",
                "caption": str(pt_opt.get("summary_en") or ""),
                "summary": str(pt_opt.get("summary_en") or ""),
                "title_en": str(pt_opt.get("title_en") or ""),
                "summary_en": str(pt_opt.get("summary_en") or ""),
                # Never present Portuguese prose as an English translation.
                # If translation is unavailable, the English route is omitted.
                "body_en": str(pt_opt.get("body_en") or ""),
                "relevance": pt_opt.get("relevance", {}),
                "article_url": pt_opt.get("article_url", ""),
                "source_url": pt_opt.get("source_url", pt_opt.get("article_url", "")),
                "source_platform": pt_opt.get("source_platform", ""),
                "source_profile": pt_opt.get("source_profile", ""),
                "networks": [],
                "body": str(pt_opt.get("body_en") or ""),
                "highlight_text_en": pt_opt.get("highlight_text_en", ""),
                "caption_narrative_en": str(pt_opt.get("summary_en") or ""),
                # A PT social card contains Portuguese overlay text. The EN
                # route can use a clean archive image, but never this card.
                "image_url": "",
                "image_delete_url": pt_opt.get("image_delete_url", ""),
                "local_image_path": "",
                "background_source_url": pt_opt.get("background_source_url", ""),
                "local_background_path": pt_opt.get("local_background_path", ""),
                "caption_instagram": str(pt_opt.get("summary_en") or ""),
                "caption_facebook": str(pt_opt.get("summary_en") or ""),
                "link": pt_opt.get("link", ""),
                "caption_en": str(pt_opt.get("summary_en") or ""),
                "score": pt_opt.get("score", 0),
            }],
            "instagram_id": pt_post.get("instagram_id", ""),
            "instagram_url": "",
            "published_at": pt_post.get("published_at", ""),
            "instagram_story_id": "",
            "facebook_id": pt_post.get("facebook_id", ""),
            "facebook_url": "",
            "facebook_story_id": "",
        }
        all_posts.append(en_entry)
        en_posts_by_key[pt_short] = en_entry
        print(f"[build_site] Criada entrada EN automatica: {en_id}")

    for post in list(all_posts):
        pid = clean_text(post.get("id") or "")
        if pid.startswith("pt_") and str(post.get("status") or "published").lower() == "published":
            _ensure_en_entry(post)

    items = []
    seen_titles_build = {}
    for post in all_posts:
        pid = clean_text(post.get("id") or "")
        # Posts EN são merged no post PT — não aparecem como entradas independentes
        if pid.startswith("en_"):
            continue
        post_status = clean_text(post.get("status") or "pending").lower()
        if not include_unpublished and post_status != "published":
            continue
        item = post_to_site_item(post, registry_by_post_id)
        if not item:
            continue

        # Enriquecer com dados do post EN correspondente
        pt_key = pid[3:] if pid.startswith("pt_") else pid
        en_post = en_posts_by_key.get(pt_key)
        if en_post:
            item_en = post_to_site_item(en_post, registry_by_post_id)
            if item_en:
                item["url_path_en"] = clean_text(item_en.get("url_path"))
                item["page_id_en"] = clean_text(item_en.get("page_id"))
                item["category_en"] = clean_text(item_en.get("category"))
                if not item.get("title_en"):
                    item["title_en"] = clean_text(item_en.get("title"))
                if not item.get("summary_en"):
                    item["summary_en"] = clean_text(item_en.get("summary"))
                if not item.get("body_en"):
                    item["body_en"] = clean_text(item_en.get("body"))
                # A versão EN usa SEMPRE os assets EN. Só se a entrada EN não tiver
                # qualquer imagem é que se aceita um banner/fundo PT limpo (nunca
                # um cartão social PT com texto em português).
                for asset_field in ("image", "banner_image", "detail_image"):
                    asset_value = clean_text(item_en.get(asset_field))
                    if asset_value:
                        item[f"{asset_field}_en"] = asset_value
                if not item.get("image_en"):
                    fallback_image = clean_text(item.get("banner_image")) or clean_text(item.get("image"))
                    if fallback_image and "/images/approved/" not in fallback_image and "/images/review/" not in fallback_image:
                        item["image_en"] = fallback_image
                if not item.get("banner_image_en"):
                    fallback_banner = clean_text(item.get("banner_image"))
                    if fallback_banner and "/images/approved/" not in fallback_banner and "/images/review/" not in fallback_banner:
                        item["banner_image_en"] = fallback_banner
                if not item.get("detail_image_en"):
                    fallback_detail = clean_text(item.get("detail_image"))
                    if fallback_detail and "/images/approved/" not in fallback_detail and "/images/review/" not in fallback_detail:
                        item["detail_image_en"] = fallback_detail
            en_opt_idx = en_post.get("selected_option", 0)
            en_opts = en_post.get("options", [])
            en_opt = en_opts[en_opt_idx] if en_opts and isinstance(en_opt_idx, int) and en_opt_idx < len(en_opts) else {}
            item["instagram_url_en"] = clean_text(en_post.get("instagram_url") or "")
            item["instagram_id_en"] = clean_text(en_post.get("instagram_id") or "")
            item["facebook_url_en"] = clean_text(en_post.get("facebook_url") or "")
            item["facebook_id_en"] = clean_text(en_post.get("facebook_id") or "")
            if en_opt:
                if not item.get("title_en"):
                    item["title_en"] = clean_text(en_opt.get("title") or en_opt.get("title_en") or "")
                if not item.get("summary_en"):
                    item["summary_en"] = clean_text(en_opt.get("summary") or en_opt.get("summary_en") or "")
                if not item.get("body_en"):
                    body_en_raw = en_opt.get("body") or en_opt.get("body_en") or ""
                    item["body_en"] = strip_hashtags(strip_social_disclaimer(body_en_raw))

        # Posts antigos sem entrada EN separada: criar uma rota EN a partir dos
        # campos traduzidos do próprio post PT. Nunca se inventa texto: a rota
        # só nasce quando existe título EN e corpo EN.
        if not item.get("url_path_en") and item.get("title_en") and item.get("body_en"):
            category_en = clean_text(item.get("category_en")) or english_category(item.get("category"))
            pseudo = {
                "id": f"{item.get('id', '')}-en",
                "title": item["title_en"],
                "category": category_en,
                "date": item.get("date", ""),
                "slot": item.get("slot", 0),
            }
            path_en = news_url_path(pseudo)
            existing_en_paths = {
                clean_text(existing.get("url_path_en"))
                for existing in items
                if clean_text(existing.get("url_path_en"))
            }
            if path_en in existing_en_paths:
                path_en = f"{path_en}-{news_page_id(pseudo)[8:16]}"
            item["url_path_en"] = path_en
            item["page_id_en"] = news_page_id(pseudo)
            item["category_en"] = category_en

        # Obter justification_en com prioridade para a opção PT se definida
        pt_opt_idx = post.get("selected_option", 0)
        pt_opts = post.get("options", [])
        pt_just_en = ""
        if pt_opts and isinstance(pt_opt_idx, int) and pt_opt_idx < len(pt_opts):
            pt_rel = pt_opts[pt_opt_idx].get("relevance") if isinstance(pt_opts[pt_opt_idx].get("relevance"), dict) else {}
            pt_just_en = clean_text(pt_rel.get("justification_en") or "")

        if pt_just_en:
            item["relevance_justification_en"] = pt_just_en
        elif en_post and not item.get("relevance_justification_en"):
            en_opt_idx = en_post.get("selected_option", 0)
            en_opts = en_post.get("options", [])
            en_opt = en_opts[en_opt_idx] if en_opts and isinstance(en_opt_idx, int) and en_opt_idx < len(en_opts) else {}
            en_rel = en_opt.get("relevance") if isinstance(en_opt.get("relevance"), dict) else {}
            item["relevance_justification_en"] = clean_text(
                en_rel.get("justification_en") or en_rel.get("justification") or ""
            )

        title_key = re.sub(r"[^a-z0-9]", "", _fold_to_ascii(item.get("title") or "").lower())[:80]
        if title_key and title_key in seen_titles_build:
            existing = seen_titles_build[title_key]
            item_anchored = "/wayback/" in str(item.get("source_url") or "")
            existing_anchored = "/wayback/" in str(existing.get("source_url") or "")
            if item_anchored and not existing_anchored:
                items[items.index(existing)] = item
                seen_titles_build[title_key] = item
            continue
        if title_key:
            seen_titles_build[title_key] = item
        items.append(item)

    items.sort(key=lambda item: (item.get("date", ""), int(item.get("slot") or 0)), reverse=True)
    published = [item for item in items if item.get("status") == "published"]
    if include_unpublished:
        approved = [item for item in items if item.get("status") == "approved"]
        editorial_items = [item for item in items if has_enduring_editorial_value(item)]
        editorial_published = [item for item in published if has_enduring_editorial_value(item)]
        editorial_approved = [item for item in approved if has_enduring_editorial_value(item)]
        public_items = editorial_published or editorial_approved or editorial_items or published or approved or items
    else:
        editorial_published = [item for item in published if has_enduring_editorial_value(item)]
        public_items = editorial_published or published
    carousel_items = select_carousel_with_tenure(public_items) if public_items else []
    metrics = build_project_metrics(items)
    today = datetime.now().date()
    coverage_end_date = f"{metrics['coverage_end_year']}-12-31"
    cdxj_state = load_json(ARQUIVO_CDXJ_STATE_FILE, {})
    domain_coverage = cdxj_state.get("domain_coverage", {}) if isinstance(cdxj_state, dict) else {}
    coverage_latest_dates = [
        clean_text(details.get("latest_date"))
        for details in domain_coverage.values()
        if isinstance(details, dict) and clean_text(details.get("latest_date"))
    ]
    coverage_first_dates = [
        clean_text(details.get("first_date"))
        for details in domain_coverage.values()
        if isinstance(details, dict) and clean_text(details.get("first_date"))
    ]
    provisional_max_topic_date = filtered_cdxj_latest_date(min(today.isoformat(), coverage_end_date))
    max_topic_date = min(
        today.isoformat(),
        coverage_end_date,
        max(coverage_latest_dates) if coverage_latest_dates else provisional_max_topic_date,
    )
    min_topic_date = min(coverage_first_dates) if coverage_first_dates else f"{metrics['coverage_start_year']}-01-01"
    metrics["coverage_start_year"] = int(min_topic_date[:4])
    metrics["coverage_end_year"] = int(max_topic_date[:4])
    if domain_coverage:
        covered_domains = sorted(domain for domain in domain_coverage if domain in NEWS_SOURCE_BRANDS or domain in metrics["news_source_domains"])
        instagram_profiles = load_python_literal(INSTAGRAM_SCRAPER_FILE, "PROFILES", {})
        pt_profiles = instagram_profiles.get("pt", []) if isinstance(instagram_profiles, dict) else []
        covered_brands = {NEWS_SOURCE_BRANDS.get(domain, domain) for domain in covered_domains}
        instagram_brands = {INSTAGRAM_SOURCE_BRANDS.get(profile, profile) for profile in pt_profiles}
        metrics["news_source_domains"] = covered_domains
        metrics["news_sources"] = len(covered_domains)
        metrics["unique_sources"] = len(covered_brands | instagram_brands)
    source_metadata = {
        domain: {
            "created_year": SOURCE_CREATED_YEARS.get(domain, metrics["coverage_start_year"]),
            "analysis_start": max(
                f"{max(metrics['coverage_start_year'], SOURCE_CREATED_YEARS.get(domain, metrics['coverage_start_year']))}-01-01",
                clean_text((domain_coverage.get(domain) or {}).get("first_date")) or "0000-01-01",
            ),
            "analysis_end": min(
                max_topic_date,
                clean_text((domain_coverage.get(domain) or {}).get("latest_date")) or max_topic_date,
            ),
            "first_capture_date": clean_text((domain_coverage.get(domain) or {}).get("first_date")),
            "latest_capture_date": clean_text((domain_coverage.get(domain) or {}).get("latest_date")) or max_topic_date,
            "search_hosts": source_search_hosts(domain),
        }
        for domain in metrics["news_source_domains"]
    }

    return {
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "default_lang": "pt",
        "source_credit": "Dados recolhidos e contextualizados a partir do Arquivo.pt.",
        "instagram_profile_url": os.environ.get("INSTAGRAM_PROFILE_URL", "https://www.instagram.com/noticiasdeontempt/"),
        "facebook_profile_url": os.environ.get("FB_PROFILE_URL", "https://www.facebook.com/noticiasdeontempt"),
        "instagram_profile_url_en": os.environ.get("INSTAGRAM_PROFILE_URL_EN", "https://www.instagram.com/yesterday.snews/"),
        "facebook_profile_url_en": os.environ.get("FB_PROFILE_URL_EN", "https://www.facebook.com/profile.php?id=1318455601360516"),
        "has_published_posts": bool(published),
        "newsletter": {
            "form_url": os.environ.get("NEWSLETTER_FORM_URL", ""),
            "enabled": True,
        },
        # O destaque do hero precisa de foto que funcione em banner largo e
        # cartão; só cai para outra notícia se nenhuma estiver validada.
        "featured": next(
            (item for item in carousel_items if item.get("banner_ready")),
            public_items[0] if public_items else None,
        ),
        "carousel": carousel_items,
        "latest": [item for item in (published[:12] if published else public_items[:12]) if item not in carousel_items],
        "all": items,
        "calendar": build_calendar_payload(items),
        "metrics": metrics,
        "topic_search": {
            "start_year": metrics["coverage_start_year"],
            "end_year": metrics["coverage_end_year"],
            "min_date": min_topic_date,
            "max_date": max_topic_date,
            "sources": metrics["news_source_domains"],
            "source_metadata": source_metadata,
            "coverage_updated_at": clean_text(cdxj_state.get("coverage_updated_at")) if isinstance(cdxj_state, dict) else "",
            "coverage_basis": "cdxj_domain" if domain_coverage else "cdxj_files",
            "coverage_precise": bool(domain_coverage),
        },
        "api_base_url": "" if static_site_only() else clean_text(os.environ.get("SITE_API_BASE_URL")),
        "runtime_mode": "static" if static_site_only() else "dynamic_fallback",
        "github_url": "https://github.com/Noticias-de-ontem/site",
        "has_published_posts": bool(published),
    }


def route_structured_data(route, title, description):
    page_type = {
        "inicio": "WebSite",
        "calendario": "CollectionPage",
        "temas": "SearchResultsPage",
        "documentacao": "WebPage",
    }.get(route, "WebPage")
    return {
        "@context": "https://schema.org",
        "@type": page_type,
        "name": title,
        "description": description,
        "url": absolute_site_url(f"{route}/"),
        "inLanguage": "pt-PT",
        "isPartOf": {
            "@type": "WebSite",
            "name": "Notícias de Ontem",
            "url": absolute_site_url(),
        },
        "isBasedOn": "https://arquivo.pt/",
    }


def story_title(item):
    title = clean_text(item.get("title")) or "Notícia preservada"
    year = clean_text(item.get("original_year"))
    if year and not re.search(rf"\b{re.escape(year)}\b", title):
        return f"{title} em {year}"
    return title


def story_structured_data(item, canonical, image, lang="pt"):
    is_en = lang == "en"
    title = (
        clean_text(item.get("title_en")) or clean_text(item.get("title"))
        if is_en
        else story_title(item)
    )
    year = clean_text(item.get("original_year"))
    if is_en and year and not re.search(rf"\b{re.escape(year)}\b", title):
        title = f"{title} in {year}"
    desc = clean_text(item.get("summary_en")) if is_en else clean_text(item.get("summary"))
    payload = {
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "headline": title,
        "description": desc or clean_text(item.get("summary")),
        "url": canonical,
        "mainEntityOfPage": canonical,
        "image": [image],
        "datePublished": clean_text(item.get("date")),
        "dateModified": datetime.now(timezone.utc).date().isoformat(),
        "articleSection": clean_text(item.get("category_en") if is_en else item.get("category")),
        "inLanguage": "en-US" if is_en else "pt-PT",
        "author": {"@type": "Organization", "name": "Notícias de Ontem"},
        "publisher": {
            "@type": "Organization",
            "name": "Notícias de Ontem",
            "url": absolute_site_url(),
            "logo": {
                "@type": "ImageObject",
                "url": absolute_site_url(f"assets/{ICON_ASSET}"),
            },
        },
        "isBasedOn": clean_text(item.get("source_url")) or "https://arquivo.pt/",
    }
    return {key: value for key, value in payload.items() if value}


def build_story_shell(source_html, prefix):
    """Shell com caminhos relativos ao prefixo dado (versão-agnóstico)."""
    shell = (
        source_html
        .replace('href="assets/', f'href="{prefix}assets/')
        .replace('src="assets/', f'src="{prefix}assets/')
    )
    shell = re.sub(
        r'href="styles\.css\?v=[^"]*"',
        f'href="{prefix}styles.css?v={SITE_ASSET_VERSION}"',
        shell,
    )
    shell = re.sub(
        r'src="app\.js\?v=[^"]*"',
        f'src="{prefix}app.js?v={SITE_ASSET_VERSION}"',
        shell,
    )
    shell = re.sub(
        r'href="\.{0,2}/assets/icon\.png\?v=[^"]*"',
        f'href="{prefix}assets/icon.png?v={SITE_ASSET_VERSION}"',
        shell,
    )
    for route in ("inicio", "calendario", "temas", "documentacao"):
        shell = shell.replace(f'href="{route}/"', f'href="{prefix}{route}/"')
    return shell


def _activate_view(html, view):
    """Na shell gerada de uma rota, ativa a vista dessa rota em vez da inicial.

    Sem isto, todas as páginas geradas trazem a home-view como ativa e o
    JavaScript só troca para a vista certa depois de ir buscar os dados,
    o que faz a página inicial aparecer visivelmente a cada refresh.
    """
    if view == "home":
        return html
    html = html.replace('id="home-view" class="view active"', 'id="home-view" class="view"')
    tag_re = re.compile(r'<section[^>]*data-view="' + re.escape(view) + r'"[^>]*>')

    def _fix(match):
        tag = match.group(0)
        if " active" in tag:
            return tag
        return re.sub(r'class="([^"]*)"', lambda c: f'class="{c.group(1)} active"', tag, count=1)

    return tag_re.sub(_fix, html, count=1)


def write_route_pages(payload):
    index_path = SITE_DIR / "index.html"
    if not index_path.exists():
        return
    source_html = index_path.read_text(encoding="utf-8")
    # Reescrita de caminhos independente da versão: um bump de
    # SITE_ASSET_VERSION não pode partir os shells aninhados quando o
    # index.html em disco ainda traz a versão anterior.
    versioned_asset_patterns = (
        (re.compile(r'href="styles\.css\?v=[^"]*"'), f'href="styles.css?v={SITE_ASSET_VERSION}"'),
        (re.compile(r'src="app\.js\?v=[^"]*"'), f'src="app.js?v={SITE_ASSET_VERSION}"'),
    )
    source_html = source_html
    for pattern, replacement in versioned_asset_patterns:
        source_html = pattern.sub(replacement, source_html)
    route_shell = build_story_shell(source_html, "../")
    route_metadata = {
        "inicio": (
            "Notícias de Ontem | Memória da imprensa portuguesa",
            "Explore notícias preservadas pelo Arquivo.pt, compare diferentes anos e descubra a memória da imprensa portuguesa em cada dia.",
            "inicio",
        ),
        "calendario": (
            "Calendário de notícias históricas | Notícias de Ontem",
            "Escolha uma data e descubra notícias de diferentes anos preservadas pelo Arquivo.pt.",
            "calendario",
        ),
        "temas": (
            "Evolução de temas na imprensa portuguesa | Notícias de Ontem",
            "Analise a evolução de até quatro temas na imprensa portuguesa preservada e filtre os resultados por jornal e período.",
            "temas",
        ),
        "documentacao": (
            "Como funciona o projeto | Notícias de Ontem",
            "Conheça as fontes, a cobertura e o método usado pelo Notícias de Ontem para selecionar conteúdos preservados pelo Arquivo.pt.",
            "documentacao",
        ),
        "noticia": (
            "Notícia preservada | Notícias de Ontem",
            "Consulte uma notícia histórica, a sua imagem, contexto e ligação verificável ao Arquivo.pt.",
            "noticia",
        ),
        "newsletter": (
            "Newsletter semanal | Notícias de Ontem",
            "Escolhe os teus temas numa mensagem e recebe todas as semanas as notícias históricas escolhidas para ti.",
            "newsletter",
        ),
    }
    home_title, home_description, home_canonical_path = route_metadata["inicio"]
    source_html = with_seo(
        source_html,
        seo_block(
            home_title,
            home_description,
            f"{home_canonical_path}/",
            route_structured_data(home_canonical_path, home_title, home_description),
        ),
    )
    index_path.write_text(source_html, encoding="utf-8")
    aliases = {
        "calendário": "calendario",
        "documentação": "documentacao",
    }
    for route in ["inicio", "calendário", "documentação", "temas", "noticia", "calendario", "documentacao", "newsletter"]:
        canonical_route = aliases.get(route, route)
        title, description, canonical_path = route_metadata[canonical_route]
        structured = route_structured_data(canonical_path, title, description)
        route_html = with_seo(
            route_shell,
            seo_block(
                title,
                description,
                f"{canonical_path}/",
                structured,
                index=canonical_route != "noticia",
            ),
        )
        route_view = {
            "inicio": "home",
            "calendario": "calendar",
            "temas": "topics",
            "documentacao": "docs",
            "noticia": "news",
            "newsletter": "newsletter",
        }[canonical_route]
        route_html = _activate_view(route_html, route_view)
        route_dir = SITE_DIR / route
        route_dir.mkdir(parents=True, exist_ok=True)
        (route_dir / "index.html").write_text(route_html, encoding="utf-8")

    news_root = SITE_DIR / "noticia"
    for child in news_root.iterdir():
        if child.is_dir():
            shutil.rmtree(child)

    indexed_story_urls = []

    alias_shell = build_story_shell(source_html, "../../")
    taken_urls = set()
    for item in payload.get("all", []):
        if clean_text(item.get("url_path")):
            taken_urls.add(clean_text(item.get("url_path")))
        page_id = clean_text(item.get("page_id"))
        if not page_id or not re.fullmatch(r"[a-z0-9-]+", page_id):
            continue
        title = story_title(item)
        description = clean_text(item.get("summary")) or f"Consulte {title} e a fonte preservada no Arquivo.pt."
        url_path = clean_text(item.get("url_path")) or f"noticia/{page_id}"
        canonical_path = f"{url_path}/"
        image_path = clean_text(item.get("detail_image") or item.get("image") or item.get("banner_image")) or f"assets/{ICON_ASSET}"
        canonical = absolute_site_url(canonical_path)
        image = absolute_site_url(image_path)
        should_index = clean_text(item.get("status")).lower() == "published"
        story_seo = seo_block(
            f"{title} | Notícias de Ontem",
            description,
            canonical_path,
            story_structured_data(item, canonical, image),
            image_path=image_path,
            index=should_index,
            og_type="article",
        )
        # Página canónica em URL limpo (noticia/AAAA/MM/DD/slug-d8/).
        depth = len(Path(url_path).parts)
        canonical_shell = build_story_shell(source_html, "../" * depth)
        story_html = _activate_view(with_seo(canonical_shell, story_seo), "news")
        story_dir = SITE_DIR / url_path
        story_dir.mkdir(parents=True, exist_ok=True)
        (story_dir / "index.html").write_text(story_html, encoding="utf-8")
        # Alias pelo id interno (ligas antigas continuam a funcionar; o
        # canonical aponta para o URL limpo).
        alias_html = _activate_view(with_seo(alias_shell, story_seo), "news")
        alias_dir = news_root / page_id
        alias_dir.mkdir(parents=True, exist_ok=True)
        (alias_dir / "index.html").write_text(alias_html, encoding="utf-8")
        if should_index:
            indexed_story_urls.append(canonical)

        # Página inglesa (se existir versão EN aprovada/publicada)
        url_path_en = clean_text(item.get("url_path_en"))
        page_id_en = clean_text(item.get("page_id_en"))
        title_en = clean_text(item.get("title_en"))
        if url_path_en and title_en:
            canonical_path_en = f"{url_path_en}/"
            canonical_en = absolute_site_url(canonical_path_en)
            desc_en = clean_text(item.get("summary_en")) or f"Read {title_en} and the source preserved on Arquivo.pt."
            story_title_en = title_en
            year_val = clean_text(item.get("original_year"))
            if year_val and not re.search(rf"\b{re.escape(year_val)}\b", story_title_en):
                story_title_en = f"{story_title_en} in {year_val}"
            image_path_en = clean_text(
                item.get("detail_image_en")
                or item.get("image_en")
                or item.get("banner_image_en")
                or image_path
            ) or f"assets/{ICON_ASSET}"
            image_en = absolute_site_url(image_path_en)
            story_seo_en = seo_block(
                f"{story_title_en} | Notícias de Ontem",
                desc_en,
                canonical_path_en,
                story_structured_data(item, canonical_en, image_en, lang="en"),
                image_path=image_path_en,
                index=should_index,
                og_type="article",
            )
            depth_en = len(Path(url_path_en).parts)
            canonical_shell_en = build_story_shell(source_html, "../" * depth_en)
            story_html_en = _activate_view(with_seo(canonical_shell_en, story_seo_en), "news")
            story_dir_en = SITE_DIR / url_path_en
            story_dir_en.mkdir(parents=True, exist_ok=True)
            (story_dir_en / "index.html").write_text(story_html_en, encoding="utf-8")
            if page_id_en and re.fullmatch(r"[a-z0-9-]+", page_id_en):
                alias_html_en = _activate_view(with_seo(alias_shell, story_seo_en), "news")
                alias_dir_en = news_root / page_id_en
                alias_dir_en.mkdir(parents=True, exist_ok=True)
                (alias_dir_en / "index.html").write_text(alias_html_en, encoding="utf-8")
            if should_index:
                indexed_story_urls.append(canonical_en)

    generated_date = clean_text(payload.get("generated_at"))[:10] or datetime.now(timezone.utc).date().isoformat()
    sitemap_urls = [
        absolute_site_url("inicio/"),
        absolute_site_url("calendario/"),
        absolute_site_url("temas/"),
        absolute_site_url("documentacao/"),
        absolute_site_url("newsletter/"),
        *indexed_story_urls,
    ]
    sitemap_entries = "\n".join(
        f"  <url><loc>{html.escape(url)}</loc><lastmod>{generated_date}</lastmod></url>"
        for url in sitemap_urls
    )
    sitemap = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{sitemap_entries}\n"
        "</urlset>\n"
    )
    (SITE_DIR / "sitemap.xml").write_text(sitemap, encoding="utf-8")
    robots = "\n".join(
        [
            "User-agent: *",
            "Allow: /",
            "Disallow: /*?id=",
            f"Sitemap: {absolute_site_url('sitemap.xml')}",
            "",
        ]
    )
    (SITE_DIR / "robots.txt").write_text(robots, encoding="utf-8")


def main():
    payload = build_payload()
    with (DATA_DIR / "news.json").open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    write_route_pages(payload)
    print(f"Site data written to {DATA_DIR / 'news.json'}")


if __name__ == "__main__":
    main()
