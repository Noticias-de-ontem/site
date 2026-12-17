import os
import re
import sys
import time
import unicodedata
from functools import lru_cache
from io import BytesIO
from urllib.parse import quote, unquote, urlparse

import numpy as np
import requests
from historical_relevance import DEFAULT_LEVEL, LEVEL_COLORS, level_short
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageStat

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


TARGET_SIZE = (1080, 1350)
SUPPORTED_LAYOUTS = {
    "template_1",
    "template_2",
    "template_3",
    "breaking",
}

LOGO_CYAN = (0, 199, 214, 255)
TITLE_HIGHLIGHT = (0, 199, 214, 255)
PURE_WHITE = (255, 255, 255, 255)
BODY_CYAN = (193, 241, 244, 255)
OFF_BLACK = (21, 24, 29, 255)
SHADOW = (0, 0, 0, 170)
BADGE_LEFT = (13, 155, 168, 230)
BADGE_RIGHT = (34, 200, 210, 230)
BADGE_BORDER = (80, 234, 242, 90)
FONT_DIR = os.path.join(os.path.dirname(__file__), "montserrat")
FONT_FILES = {
    "black": "Montserrat-Black.ttf",
    "black_italic": "Montserrat-BlackItalic.ttf",
    "bold": "Montserrat-Bold.ttf",
    "extra_bold": "Montserrat-ExtraBold.ttf",
    "extra_bold_italic": "Montserrat-ExtraBoldItalic.ttf",
    "medium": "Montserrat-Medium.ttf",
    "regular": "Montserrat-Regular.ttf",
    "semi_bold": "Montserrat-SemiBold.ttf",
}
BLOCKED_SOURCE_HOST_TERMS = {
    "gettyimages",
    "alamy",
    "shutterstock",
    "istockphoto",
    "dreamstime",
    "depositphotos",
    "adobestock",
    "123rf",
    "freepik",
    "reuters",
    "apnews",
    "apimages",
    "afp",
    "epa",
    "cnn",
    "bbc",
    "nytimes",
    "theguardian",
    "guardian",
    "sicnoticias",
    "publico",
    "expresso",
    "observador",
    "rtp",
    "correiodamanha",
    "jn.pt",
    "instagram",
    "cdninstagram",
    "fbcdn",
    "facebook",
}
BLOCKED_METADATA_TERMS = {
    "watermark",
    "logo",
    "logos",
    "shutterstock",
    "getty",
    "alamy",
    "reuters",
    "afp",
    "associated press",
    "ap photo",
    "bbc news",
    "cnn",
    "sic noticias",
    "publico",
    "expresso",
    "observador",
    "newspaper",
    "headline",
    "breaking news",
    "screenshot",
    "screen shot",
    "infographic",
    "graphic",
    "poster",
    "meme",
    "caption",
    "djvu",
    "pdf",
    "book scan",
    "page scan",
    "document scan",
    "manuscript",
    "text page",
    "scanned page",
}
BLOCKED_IMAGE_URL_TERMS = {
    ".djvu",
    ".pdf",
    ".svg",
}
QUERY_NEGATIVE_TERMS = [
    "-logo",
    "-logos",
    "-watermark",
    "-headline",
    "-screenshot",
    "-infographic",
    "-graphic",
    "-poster",
    "-meme",
    "-caption",
    "-shutterstock",
    "-getty",
    "-alamy",
    "-reuters",
    "-afp",
    "-ap",
    "-cnn",
    "-bbc",
    "-sicnoticias",
    "-publico",
    "-expresso",
    "-observador",
    "-djvu",
    "-pdf",
    "-svg",
]
VOLATILE_IMAGE_HOST_TERMS = {
    "instagram.com",
    "instagram.",
    "cdninstagram.com",
    "cdninstagram",
    "fbcdn",
    "fbcdn.net",
    "fbsbx.com",
    "lookaside.fbsbx",
    "facebook.com",
    "facebook.net",
    "fna.fbcdn",
    "scontent",
}
MIN_BACKGROUND_WIDTH = 1000
MIN_BACKGROUND_HEIGHT = 1000


def _normalize_text_value(text, uppercase=False):
    if text is None:
        text = ""
    normalized = unicodedata.normalize("NFC", str(text)).strip()
    return normalized.upper() if uppercase else normalized


def _fold_text_for_compare(text):
    folded = unicodedata.normalize("NFKD", _normalize_text_value(text).casefold())
    folded = "".join(ch for ch in folded if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^\w]+", " ", folded).strip()


def _is_redundant_description(title, description):
    title_folded = _fold_text_for_compare(title)
    description_folded = _fold_text_for_compare(description)
    if not title_folded or not description_folded:
        return False
    if description_folded == title_folded or description_folded in title_folded:
        return True

    title_words = {word for word in title_folded.split() if len(word) > 3}
    description_words = {word for word in description_folded.split() if len(word) > 3}
    if len(description_words) < 5 or not title_words:
        return False
    overlap = len(title_words & description_words) / max(len(description_words), 1)
    return overlap >= 0.90


def _build_background_search_query(title, background_query, category):
    title_clean = " ".join(_normalize_text_value(title).split())
    query_clean = " ".join(_normalize_text_value(background_query).split())
    category_clean = " ".join(_normalize_text_value(category).split())

    if not query_clean:
        query_clean = title_clean
    elif title_clean:
        query_folded = _fold_text_for_compare(query_clean)
        title_folded = _fold_text_for_compare(title_clean)
        query_is_generic = len(query_folded.split()) <= 4 and query_folded not in title_folded
        if query_is_generic:
            query_clean = f"{title_clean} {query_clean}"

    if category_clean and category_clean.lower() not in query_clean.lower():
        query_clean = f"{query_clean} {category_clean}".strip()

    return query_clean[:180].strip()


def _background_search_candidates(title, theme, category):
    """Keep every automatic image search anchored to the story."""
    title = " ".join(str(title or "").split())
    theme = " ".join(str(theme or "").split())
    category = " ".join(str(category or "").split())
    short_theme = " ".join(theme.split()[:3])
    candidates = (" ".join(filter(None, (title, theme, category))), title,
                  " ".join(filter(None, (title, short_theme))))
    return list(dict.fromkeys(value[:220].strip() for value in candidates if value))


def _is_blocked_image_candidate(url, mime="", metadata_text=""):
    value = f"{url or ''} {metadata_text or ''}".casefold()
    if any(term in value for term in BLOCKED_IMAGE_URL_TERMS):
        return True
    labels = _fold_text_for_compare(unquote(value)).replace("_", " ")
    if re.search(r"\b(?:chart|graph|diagram|map|plot|grafico|diagrama|mapa|fatalities)\b", labels):
        return True
    if mime:
        mime_value = str(mime).casefold()
        allowed_mimes = {"image/jpeg", "image/jpg", "image/png", "image/webp"}
        if mime_value not in allowed_mimes:
            return True
    return any(term in value for term in BLOCKED_METADATA_TERMS)


def _fallback_font_candidates(key):
    win_dir = os.environ.get("WINDIR", "C:\\Windows")
    bold = os.path.join(win_dir, "Fonts", "arialbd.ttf")
    regular = os.path.join(win_dir, "Fonts", "arial.ttf")

    mapping = {
        "medium": [regular],
        "regular": [regular],
    }
    return mapping.get(key, [bold, regular]) + [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]


@lru_cache(maxsize=None)
def get_font(key, size):
    filename = FONT_FILES.get(key)
    if filename:
        font_path = os.path.join(FONT_DIR, filename)
        if os.path.exists(font_path):
            return ImageFont.truetype(font_path, size)

    for candidate in _fallback_font_candidates(key):
        if os.path.exists(candidate):
            return ImageFont.truetype(candidate, size)

    return ImageFont.load_default()


def _face_focus_offsets(image):
    """Ponto focal (x, y) normalizado com base nos rostos detetados."""
    try:
        boxes = _detect_face_boxes(image)
    except Exception:
        return 0.5, 0.5
    if not boxes:
        return 0.5, 0.5
    total_weight = sum(_box_area(box) for box in boxes) or 1
    center_x = sum((box[0] + box[2]) / 2 * _box_area(box) for box in boxes) / total_weight / max(image.width, 1)
    center_y = sum((box[1] + box[3]) / 2 * _box_area(box) for box in boxes) / total_weight / max(image.height, 1)
    # Os rostos ficam melhor no terço superior do enquadramento final.
    return min(max(center_x, 0.0), 1.0), min(max(center_y - 0.12, 0.0), 1.0)


def fit_and_crop(image, target_size):
    image = image.convert("RGBA")
    source_ratio = image.width / image.height
    target_ratio = target_size[0] / target_size[1]
    focus_x, focus_y = _face_focus_offsets(image)

    if source_ratio > target_ratio:
        resized_height = target_size[1]
        resized_width = int(resized_height * source_ratio)
        image = image.resize((resized_width, resized_height), Image.Resampling.LANCZOS)
        max_left = max(resized_width - target_size[0], 0)
        left = int(max_left * focus_x)
        image = image.crop((left, 0, left + target_size[0], target_size[1]))
    else:
        resized_width = target_size[0]
        resized_height = int(resized_width / source_ratio)
        image = image.resize((resized_width, resized_height), Image.Resampling.LANCZOS)
        max_top = max(resized_height - target_size[1], 0)
        top = int(max_top * focus_y)
        image = image.crop((0, top, target_size[0], top + target_size[1]))

    return image


def _build_search_query(query):
    base_terms = " ".join((query or "").split())
    negatives = " ".join(QUERY_NEGATIVE_TERMS)
    return f"{base_terms} {negatives}".strip()


def _candidate_metadata_text(item):
    return " ".join(
        str(value or "")
        for value in [
            item.get("title", ""),
            item.get("snippet", ""),
            item.get("displayLink", ""),
            item.get("link", ""),
            item.get("image", {}).get("contextLink", ""),
        ]
    ).casefold()


def _candidate_host(item):
    for raw_url in [
        item.get("image", {}).get("contextLink", ""),
        item.get("displayLink", ""),
        item.get("link", ""),
    ]:
        if not raw_url:
            continue
        parsed = urlparse(raw_url if "://" in raw_url else f"https://{raw_url}")
        host = parsed.netloc.casefold()
        if host:
            return host
    return ""


def _url_host(url):
    if not url:
        return ""
    try:
        parsed = urlparse(url if "://" in str(url) else f"https://{url}")
        return parsed.netloc.casefold()
    except Exception:
        return ""


def is_volatile_image_url(url):
    raw_value = str(url or "")
    values = []
    current = raw_value
    for _ in range(4):
        folded = current.casefold()
        if folded not in values:
            values.append(folded)
        decoded = unquote(current)
        if decoded == current:
            break
        current = decoded

    for value in values:
        if any(term in value for term in VOLATILE_IMAGE_HOST_TERMS):
            return True
        host = _url_host(value)
        if host and any(term in host for term in VOLATILE_IMAGE_HOST_TERMS):
            return True
    return False


def _metadata_is_blocked(item):
    host = _candidate_host(item)
    if any(term in host for term in BLOCKED_SOURCE_HOST_TERMS):
        return True

    metadata_text = _candidate_metadata_text(item)
    return any(term in metadata_text for term in BLOCKED_METADATA_TERMS)


def _prepare_binary_mask(mask_array):
    mask_image = Image.fromarray((mask_array.astype(np.uint8) * 255), mode="L")
    mask_image = mask_image.filter(ImageFilter.MaxFilter(3))
    mask_image = mask_image.filter(ImageFilter.MinFilter(3))
    return np.array(mask_image) > 0


def _component_boxes(mask):
    height, width = mask.shape
    visited = np.zeros_like(mask, dtype=bool)
    components = []

    for y in range(height):
        for x in range(width):
            if not mask[y, x] or visited[y, x]:
                continue

            stack = [(x, y)]
            visited[y, x] = True
            min_x = max_x = x
            min_y = max_y = y
            area = 0

            while stack:
                current_x, current_y = stack.pop()
                area += 1
                min_x = min(min_x, current_x)
                max_x = max(max_x, current_x)
                min_y = min(min_y, current_y)
                max_y = max(max_y, current_y)

                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        if dx == 0 and dy == 0:
                            continue
                        next_x = current_x + dx
                        next_y = current_y + dy
                        if next_x < 0 or next_x >= width or next_y < 0 or next_y >= height:
                            continue
                        if visited[next_y, next_x] or not mask[next_y, next_x]:
                            continue
                        visited[next_y, next_x] = True
                        stack.append((next_x, next_y))

            components.append(
                {
                    "x1": min_x,
                    "x2": max_x,
                    "y1": min_y,
                    "y2": max_y,
                    "width": max_x - min_x + 1,
                    "height": max_y - min_y + 1,
                    "area": area,
                }
            )

    return components


def _looks_like_overlay_text_or_watermark(image):
    rgb = image.convert("RGB")
    scale = 420 / max(rgb.width, rgb.height)
    resized = rgb.resize(
        (max(1, int(rgb.width * scale)), max(1, int(rgb.height * scale))),
        Image.Resampling.LANCZOS,
    )

    rgb_array = np.asarray(resized).astype(np.int16)
    gray = np.asarray(resized.convert("L")).astype(np.int16)
    blurred = np.asarray(resized.convert("L").filter(ImageFilter.GaussianBlur(7))).astype(np.int16)
    saturation = rgb_array.max(axis=2) - rgb_array.min(axis=2)
    contrast = np.abs(gray - blurred)

    bright_text = (gray >= 220) & (contrast >= 34) & (saturation <= 42)
    dark_text = (gray <= 28) & (contrast >= 34) & (saturation <= 42)
    candidate_mask = _prepare_binary_mask(bright_text | dark_text)

    components = _component_boxes(candidate_mask)
    if not components:
        return False

    height, width = candidate_mask.shape
    suspicious_large = 0
    suspicious_corner = 0

    for component in components:
        width_ratio = component["width"] / width
        height_ratio = component["height"] / height
        top_band = component["y2"] <= int(height * 0.24)
        bottom_band = component["y1"] >= int(height * 0.76)
        left_corner = component["x2"] <= int(width * 0.35)
        right_corner = component["x1"] >= int(width * 0.65)
        is_corner = (top_band or bottom_band) and (left_corner or right_corner)

        if component["area"] >= 120 and width_ratio >= 0.18 and height_ratio <= 0.14:
            suspicious_large += 1
        if component["area"] >= 55 and is_corner and width_ratio >= 0.07 and height_ratio <= 0.12:
            suspicious_corner += 1

    coverage = float(candidate_mask.mean())
    return suspicious_large >= 1 or suspicious_corner >= 2 or coverage >= 0.045


_UA_HEADERS = {
    "User-Agent": (
        "NoticiasDeOntem/1.0 (https://github.com/Noticias-de-ontem/site; background image lookup)"
    )
}
_SEARCH_COOLDOWN = {}


def _search_get(url, params=None, headers=None, timeout=10, attempts=3):
    """GET de pesquisa com retry em erros transitorios (timeout, ligacao, 5xx).

    Devolve a resposta da primeira tentativa com 200 (ou 4xx, que nao
    melhora com retry), ou None se todas as tentativas falharem. Os
    timeouts curtos do Arquivo.pt/Openverse rebentavam a procura a
    primeira; um soluco de rede ja nao deixa o post sem foto.
    """
    host = urlparse(url).hostname or url
    if _SEARCH_COOLDOWN.get(host, 0) > time.monotonic():
        return None
    last_exc = None
    for attempt in range(1, attempts + 1):
        try:
            res = requests.get(url, params=params, headers=headers or _UA_HEADERS, timeout=timeout)
            if res.status_code == 429:
                _SEARCH_COOLDOWN[host] = time.monotonic() + 120
                return None
            if res.status_code == 200 or 400 <= res.status_code < 500:
                return res
            print(f"Busca de imagem: HTTP {res.status_code} em {url} (tentativa {attempt}/{attempts}).")
            last_exc = None
        except requests.exceptions.ConnectionError as exc:
            # An unreachable host affects every subsequent image query too.
            _SEARCH_COOLDOWN[host] = time.monotonic() + 300
            print(f"Busca de imagem: ligação indisponível em {host}; a usar outra fonte.")
            return None
        except requests.exceptions.Timeout as exc:
            last_exc = exc
            _SEARCH_COOLDOWN[host] = time.monotonic() + 300
            print(f"Busca de imagem: tempo esgotado em {host}; a usar outra fonte.")
            return None
        except requests.exceptions.RequestException as exc:
            last_exc = exc
            print(f"Busca de imagem: erro transitorio em {url} (tentativa {attempt}/{attempts}): {exc}")
        if attempt < attempts:
            time.sleep(2 * attempt)
    if last_exc is not None:
        print(f"Busca de imagem: desistiu de {url} apos {attempts} tentativas ({last_exc}).")
    _SEARCH_COOLDOWN[host] = time.monotonic() + 60
    return None


def _download_image_from_url(image_url, headers=None):
    # 20 s: os downloads do Arquivo.pt (wayback) sao lentos; com 8 s o
    # candidato era descartado em silencio e o post ficava sem foto.
    response = requests.get(image_url, headers=headers or _UA_HEADERS, timeout=20)
    response.raise_for_status()
    return Image.open(BytesIO(response.content)).convert("RGBA")


def _usable_background_image(image, target_size):
    if image.width < MIN_BACKGROUND_WIDTH or image.height < MIN_BACKGROUND_HEIGHT:
        return None
    if _looks_like_overlay_text_or_watermark(image):
        return None
    return fit_and_crop(image, target_size)


_TITLE_STOPWORDS = {
    "a", "o", "e", "as", "os", "um", "uma", "de", "do", "da", "dos", "das", "em", "no", "na",
    "nos", "nas", "para", "com", "que", "ao", "aos", "por", "pelo", "pela", "sem", "sob",
    "sobre", "entre", "the", "of", "in", "on", "at", "and", "for", "with", "from", "by",
}


def _page_title_relevant(query, title):
    """Exige partilha de palavras reais entre a consulta e o título do artigo."""
    query_tokens = {
        token
        for token in (_normalize_for_match(part) for part in str(query or "").split())
        if len(token) >= 3 and token not in _TITLE_STOPWORDS and not token.isdigit()
    }
    if not query_tokens:
        return True
    title_tokens = {
        token
        for token in (_normalize_for_match(part) for part in str(title or "").split())
        if token
    }
    return bool(query_tokens & title_tokens)


def _image_matches_story(story_title, metadata):
    """Require a meaningful link between an automatic image and the story."""
    if not story_title:
        return True
    title = _fold_text_for_compare(story_title)
    candidate = _fold_text_for_compare(unquote(str(metadata or "")).replace("_", " "))
    if re.search(r"\b(?:chart|graph|diagram|map|grafico|diagrama|mapa|fatalities)\b", candidate):
        return False
    generic = _TITLE_STOPWORDS | {
        "file", "commons", "wikimedia", "wikipedia", "image", "imagem", "photo", "foto",
        "portugal", "nacional", "governo", "ministro", "ministra", "presidente", "politica",
        "parlamento", "tribunal", "assembleia", "policia", "partido", "empresa", "estado",
        "ministerio", "camara", "autoridade", "presidencia", "justica",
        "noticia", "noticias", "anuncia", "anunciou", "revela", "revelou", "aprova", "aprovou",
        "decide", "decidiu", "afirma", "afirmou", "sobre", "depois", "novo", "nova", "novos", "novas",
        "assina", "assinam", "sobe", "desce", "descida", "aprovação", "aprovações",
    }
    def terms(value):
        return {word for word in re.findall(r"[a-z0-9]+", value)
                if len(word) >= 4 and word not in generic and not word.isdigit()}
    left, right = terms(title), terms(candidate)
    matches = {word for word in left if word in right or (len(word) >= 6 and any(
        len(other) >= 6 and word[:5] == other[:5] for other in right))}
    named = set(re.findall(r"\b[A-Z][A-Z0-9]{2,}\b", str(story_title)))
    first = str(story_title).split(maxsplit=1)[0] if str(story_title).split() else ""
    if first.istitle() and len(first) >= 5:
        named.add(first)
    named = {_fold_text_for_compare(word) for word in named} - generic
    candidate_words = set(re.findall(r"[a-z0-9]+", candidate))
    return bool(named & candidate_words) or len(matches) >= 2 or any(len(word) >= 7 for word in matches)


def _fetch_wikipedia_lead_image(query, lang, target_size, exclude_urls=None, story_title=""):
    """Fotografia principal do artigo da Wikipédia sobre o tema."""
    excluded = {url for url in (exclude_urls or []) if url}
    wiki_langs = [lang] + (["en"] if lang != "en" else [])
    for wiki_lang in wiki_langs:
        try:
            res = _search_get(
                f"https://{wiki_lang}.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "format": "json",
                    "generator": "search",
                    "gsrsearch": " ".join(str(query or "").split()),
                    "gsrlimit": 3,
                    "prop": "pageimages",
                    "piprop": "thumbnail",
                    "pithumbsize": 1600,
                },
                headers=_UA_HEADERS,
                timeout=10,
            )
            if res is None or res.status_code != 200:
                continue
            pages = (res.json().get("query", {}) or {}).get("pages", {}) or {}
            for page in sorted(pages.values(), key=lambda item: item.get("index", 99)):
                page_title = str(page.get("title", ""))
                if not _page_title_relevant(query, page_title) or not _image_matches_story(story_title, page_title):
                    continue
                thumb_url = (page.get("thumbnail") or {}).get("source", "")
                if not thumb_url or thumb_url in excluded:
                    continue
                metadata_text = f"{page_title} wikipedia {wiki_lang}"
                if _is_blocked_image_candidate(thumb_url, metadata_text=metadata_text):
                    continue
                try:
                    image = _download_image_from_url(thumb_url, headers=_UA_HEADERS)
                except Exception:
                    continue
                fitted = _usable_background_image(image, target_size)
                if fitted:
                    return fitted, f"https://{wiki_lang}.wikipedia.org/wiki/{quote(page_title.replace(' ', '_'))}"
        except Exception as exc:
            print(f"[{lang}] Erro Wikipédia: {exc}")
    return None, ""


_OPENVERSE_DISABLED = False


def _fetch_openverse_image(query, lang, target_size, exclude_urls=None, story_title=""):
    """Pesquisa imagens licenciadas em toda a internet via Openverse."""
    global _OPENVERSE_DISABLED
    if _OPENVERSE_DISABLED:
        return None, ""
    headers = {**_UA_HEADERS, "Accept": "application/json"}
    openverse_key = os.environ.get("OPENVERSE_API_KEY")
    if openverse_key:
        headers["Authorization"] = f"Token {openverse_key}"
    res = _search_get(
        "https://api.openverse.org/v1/images/",
        params={
            "q": " ".join(str(query or "").split()),
            "page_size": 6,
            "mature": "false",
        },
        headers=headers,
        timeout=10,
    )
    if res is None:
        # Falha transitoria apos retries: nao desativa a fonte para a
        # proxima ronda; volta a ser tentada com a proxima consulta.
        return None, ""
    if res.status_code != 200:
        _OPENVERSE_DISABLED = True
        print(f"[{lang}] Openverse indisponível ({res.status_code}).")
        return None, ""
    try:
        excluded = {url for url in (exclude_urls or []) if url}
        for item in res.json().get("results", []):
            image_url = item.get("url", "")
            if not image_url or image_url in excluded:
                continue
            if is_volatile_image_url(image_url):
                continue
            metadata_text = " ".join(
                str(item.get(key) or "") for key in ("title", "creator", "foreign_landing_url")
            )
            if (_is_blocked_image_candidate(image_url, metadata_text=metadata_text)
                    or not _image_matches_story(story_title, item.get("title") or item.get("foreign_landing_url"))):
                continue
            try:
                image = _download_image_from_url(image_url, headers=_UA_HEADERS)
            except Exception:
                continue
            fitted = _usable_background_image(image, target_size)
            if fitted:
                return fitted, item.get("foreign_landing_url") or image_url
    except Exception as exc:
        print(f"[{lang}] Erro Openverse: {exc}")
    return None, ""


def fetch_background_image(
    query,
    lang,
    target_size=TARGET_SIZE,
    manual_url="",
    exclude_urls=None,
    story_title="",
    **kwargs,
):
    story_title = story_title or query
    if manual_url:
        if is_volatile_image_url(manual_url):
            print(f"[{lang}] Imagem manual ignorada: URL temporario do Instagram/Facebook CDN.")
            print(f"[{lang}] Vou tentar pesquisa automatica de imagem como fallback...")
        else:
            # O fundo manual e a foto aprovada: 3 tentativas (20 s cada),
            # porque um timeout transitorio nao pode trocar a foto do post.
            # Se falhar tudo, cai para a pesquisa automatica como antes —
            # mas o publicador recusa esse resultado quando ha um fundo
            # manual definido (ver publisher.py), por isso um post aprovado
            # nunca sai com outra foto. No pre-gerador a pesquisa continua
            # a valer, porque la a foto ainda vai ser revista.
            last_exc = None
            for _attempt in range(1, 4):
                try:
                    image = _download_image_from_url(manual_url)
                    return fit_and_crop(image, target_size), manual_url
                except Exception as exc:
                    last_exc = exc
                    print(f"[{lang}] Erro imagem manual (tentativa {_attempt}/3): {exc}")
                    if _attempt < 3:
                        time.sleep(5)
            print(f"[{lang}] Erro imagem manual apos 3 tentativas: {last_exc}")
            print(f"[{lang}] Vou tentar pesquisa automatica de imagem como fallback...")

    # 1. Wikimedia Commons fallback
    if query:
        try:
            print(f"[{lang}][Wikimedia] A pesquisar imagem para: {query}...")
            excluded = {url for url in (exclude_urls or []) if url}
            headers = {
                "User-Agent": (
                    "NoticiasDeOntem/1.0 "
                    "(https://github.com/; image background lookup)"
                )
            }
            res = _search_get(
                "https://commons.wikimedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": " ".join(str(query or "").split()),
                    "gsrnamespace": 6,
                    "gsrlimit": 6,
                    "prop": "imageinfo",
                    "iiprop": "url|mime",
                    "iiurlwidth": max(target_size),
                    "format": "json",
                },
                headers=headers,
                timeout=10,
            )
            if res is not None and res.status_code == 200:
                pages = (res.json().get("query", {}) or {}).get("pages", {}) or {}
                for page in pages.values():
                    info = (page.get("imageinfo") or [{}])[0]
                    image_url = info.get("thumburl") or info.get("url") or ""
                    if not image_url or image_url in excluded:
                        continue
                    source_url = info.get("descriptionurl") or image_url
                    metadata_text = f"{page.get('title', '')} {source_url}"
                    if (_is_blocked_image_candidate(image_url, info.get("mime", ""), metadata_text)
                            or not _image_matches_story(story_title, page.get("title"))):
                        continue
                    try:
                        image = _download_image_from_url(image_url, headers=headers)
                        if image.width >= MIN_BACKGROUND_WIDTH and image.height >= MIN_BACKGROUND_HEIGHT:
                            if not _looks_like_overlay_text_or_watermark(image):
                                return fit_and_crop(image, target_size), source_url
                    except Exception:
                        continue
        except Exception as exc:
            print(f"[{lang}] Erro Wikimedia: {exc}")

    # 2. Wikipédia costuma ter a fotografia principal de pessoas, equipas e
    # lugares; o Openverse pesquisa imagens licenciadas por toda a internet.
    if query:
        image, source_url = _fetch_wikipedia_lead_image(query, lang, target_size, exclude_urls, story_title)
        if image:
            return image, source_url
        image, source_url = _fetch_openverse_image(query, lang, target_size, exclude_urls, story_title)
        if image:
            return image, source_url

    # 3. Fallback to Arquivo.pt imagesearch
    if query:
        print(f"[{lang}][Arquivo.pt] A pesquisar imagens no Arquivo.pt para: {query}...")
        try:
            headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
                )
            }
            res = _search_get("https://arquivo.pt/imagesearch", params={"q": query, "format": "json", "limit": 6}, timeout=20)
            if res is not None and res.status_code == 200:
                data = res.json()
                items = data.get("responseItems", [])
                excluded = {url for url in (exclude_urls or []) if url}
                for item in items:
                    try:
                        w = int(item.get("imgWidth") or 0)
                        h = int(item.get("imgHeight") or 0)
                        if (w and w < MIN_BACKGROUND_WIDTH) or (h and h < MIN_BACKGROUND_HEIGHT):
                            continue
                    except (TypeError, ValueError):
                        pass
                    img_archive_url = item.get("imgLinkToArchive") or item.get("imgURL")
                    if not img_archive_url or img_archive_url in excluded:
                        continue
                    if is_volatile_image_url(img_archive_url):
                        continue
                    if _is_blocked_image_candidate(
                        img_archive_url,
                        metadata_text=" ".join(str(item.get(key, "")) for key in ("title", "pageTitle", "imgAlt", "pageLinkToArchive")),
                    ):
                        continue
                    image_metadata = " ".join(str(item.get(key) or "") for key in ("title", "pageTitle", "imgAlt"))
                    if not _image_matches_story(story_title, image_metadata):
                        continue
                    try:
                        image = _download_image_from_url(img_archive_url, headers=headers)
                        if image.width >= MIN_BACKGROUND_WIDTH and image.height >= MIN_BACKGROUND_HEIGHT:
                            if not _looks_like_overlay_text_or_watermark(image):
                                source_url = item.get("pageLinkToArchive") or img_archive_url
                                return fit_and_crop(image, target_size), source_url
                    except Exception:
                        continue
        except Exception as exc:
            print(f"[{lang}] Erro ao buscar imagem no Arquivo.pt: {exc}")

    return None, ""


def _build_gradient(size, top_rgba, bottom_rgba):
    gradient = Image.new("RGBA", size)
    draw = ImageDraw.Draw(gradient)
    max_y = max(size[1] - 1, 1)

    for y in range(size[1]):
        mix = y / max_y
        color = tuple(
            int(top_rgba[index] * (1.0 - mix) + bottom_rgba[index] * mix)
            for index in range(4)
        )
        draw.line((0, y, size[0], y), fill=color)

    return gradient


def _build_vertical_fade(size, start_ratio, end_alpha, color=(0, 0, 0)):
    overlay = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    start_y = int(size[1] * start_ratio)
    fade_height = max(size[1] - start_y, 1)

    for y in range(start_y, size[1]):
        mix = (y - start_y) / fade_height
        alpha = int(end_alpha * mix)
        draw.line((0, y, size[0], y), fill=(*color, alpha))

    return overlay


def _build_top_fade(size, end_ratio, end_alpha, color=(255, 255, 255)):
    overlay = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    end_y = max(int(size[1] * end_ratio), 1)

    for y in range(end_y):
        mix = 1.0 - (y / end_y)
        alpha = int(end_alpha * mix)
        draw.line((0, y, size[0], y), fill=(*color, alpha))

    return overlay


def _default_background(size):
    # Fundo escuro da marca (estilo "última hora"): sem foto, o essencial é
    # o texto branco sobre um preto profundo, não um cinza lavado.
    return _build_gradient(size, (30, 33, 39, 255), (10, 13, 16, 255)).filter(ImageFilter.GaussianBlur(2))


def _load_fallback_background(template_path, size):
    if template_path and os.path.exists(template_path):
        try:
            template = Image.open(template_path).convert("RGBA")
            return fit_and_crop(template, size)
        except Exception:
            pass
    return _default_background(size)


def _prepare_dark_background(background_image, template_path, size):
    if background_image is None:
        background_image = _load_fallback_background(template_path, size)
    else:
        # Foto em full-bleed com as cores naturais: o escuro fica apenas no
        # degradé local atrás do texto, aplicado por cada template.
        background_image = fit_and_crop(background_image, size)
        background_image = ImageEnhance.Contrast(background_image).enhance(1.04)
        background_image = background_image.filter(ImageFilter.GaussianBlur(0.6))

    return background_image


def _prepare_template_1_background(background_image, template_path, size):
    background = _prepare_dark_background(background_image, template_path, size)
    background = Image.alpha_composite(background, _build_vertical_fade(size, 0.42, 235))
    return background


def _prepare_template_2_background(background_image, template_path, size):
    background = _prepare_dark_background(background_image, template_path, size)
    # O texto do template 2 vive na metade superior: faixa escura no topo,
    # foto a mostrar-se na parte inferior.
    background = Image.alpha_composite(background, _build_top_fade(size, 0.58, 215, color=(0, 0, 0)))
    return background


def _prepare_template_3_background(background_image, template_path, size):
    background = _prepare_dark_background(background_image, template_path, size)
    background = Image.alpha_composite(background, _build_vertical_fade(size, 0.40, 225))
    return background


def _prepare_breaking_background(background_image, template_path, size):
    canvas = Image.new("RGBA", size, (0, 0, 0, 255))

    if background_image is not None:
        image = fit_and_crop(background_image, size)
        image = ImageEnhance.Color(image).enhance(0.22)
        image = image.filter(ImageFilter.GaussianBlur(10))
        # Veu preto de 60% sobre a foto (alfa 153). Antes era um gradiente
        # de 84-96% com brilho a 20% e mistura a 12%, que apagava a foto
        # por completo; com o veu a 60% a foto mostra-se a cerca de 40%.
        image = Image.alpha_composite(image, _build_gradient(size, (0, 0, 0, 153), (0, 0, 0, 153)))
        canvas = image

    return canvas


def _normalize_for_match(text):
    cleaned = unicodedata.normalize("NFKD", text.casefold())
    cleaned = "".join(ch for ch in cleaned if unicodedata.category(ch) != "Mn")
    return re.sub(r"^[^\w]+|[^\w]+$", "", cleaned)


def _title_tokens(title_text, highlight_text):
    clean_title = " ".join(_normalize_text_value(title_text).split()).upper()
    tokens = [{"text": token, "highlight": False} for token in clean_title.split()]

    clean_highlight = " ".join(_normalize_text_value(highlight_text).split()).upper()
    if not tokens or not clean_highlight:
        return tokens

    normalized_title = [_normalize_for_match(token["text"]) for token in tokens]
    normalized_highlight = [
        _normalize_for_match(token)
        for token in clean_highlight.split()
        if _normalize_for_match(token)
    ]

    if not normalized_highlight:
        return tokens

    for start in range(len(tokens) - len(normalized_highlight) + 1):
        if normalized_title[start:start + len(normalized_highlight)] == normalized_highlight:
            for index in range(start, start + len(normalized_highlight)):
                tokens[index]["highlight"] = True
            break

    # Garante SEMPRE pelo menos 1 a 2 palavras-chave no título destacadas a azul (TITLE_HIGHLIGHT)
    if tokens and not any(token["highlight"] for token in tokens):
        _stopwords = {
            "A", "O", "AS", "OS", "UM", "UMA", "UNS", "UMAS", "DE", "DO", "DA", "DOS", "DAS",
            "EM", "NO", "NA", "NOS", "NAS", "E", "OU", "COM", "POR", "PARA", "SE", "QUE",
            "THE", "AN", "IN", "ON", "AT", "TO", "FOR", "OF", "WITH", "BY", "FROM", "AND", "OR", "AS", "IS"
        }
        highlighted_count = 0
        started = False
        for token in tokens:
            norm_word = _normalize_for_match(token["text"])
            if norm_word and norm_word not in _stopwords:
                token["highlight"] = True
                highlighted_count += 1
                started = True
                if highlighted_count >= 2:
                    break
            elif started:
                break
        if not any(token["highlight"] for token in tokens):
            tokens[0]["highlight"] = True

    return tokens


def _measure_text(draw, text, font):
    if not text:
        return 0, 0
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def _wrap_tokens(draw, tokens, font, max_width):
    if not tokens:
        return []

    lines = []
    current = []

    for token in tokens:
        trial = current + [token]
        trial_text = " ".join(item["text"] for item in trial)
        trial_width, _ = _measure_text(draw, trial_text, font)

        if current and trial_width > max_width:
            lines.append(current)
            current = [token]
        else:
            current = trial

    if current:
        lines.append(current)

    return lines


def _wrap_text(draw, text, font, max_width):
    words = " ".join((text or "").split()).split()
    if not words:
        return []

    lines = []
    current = []

    for word in words:
        trial = current + [word]
        trial_text = " ".join(trial)
        trial_width, _ = _measure_text(draw, trial_text, font)

        if current and trial_width > max_width:
            lines.append(" ".join(current))
            current = [word]
        else:
            current = trial

    if current:
        lines.append(" ".join(current))

    return lines


def _fit_title(draw, title_text, highlight_text, max_width, max_height, max_lines=3, largest=100, smallest=60):
    tokens = _title_tokens(title_text, highlight_text)

    for size in range(largest, smallest - 1, -2):
        font = get_font("black", size)
        lines = _wrap_tokens(draw, tokens, font, max_width)
        line_height = _measure_text(draw, "ÁQ", font)[1]
        spacing = max(3, int(size * 0.08))
        total_height = line_height * len(lines) + spacing * max(0, len(lines) - 1)

        if len(lines) <= max_lines and total_height <= max_height:
            return font, lines, line_height, spacing

    for extra_size in range(smallest - 2, 36, -2):
        font = get_font("black", extra_size)
        lines = _wrap_tokens(draw, tokens, font, max_width)
        line_height = _measure_text(draw, "ÁQ", font)[1]
        spacing = max(3, int(extra_size * 0.08))
        total_height = line_height * len(lines) + spacing * max(0, len(lines) - 1)
        if len(lines) <= max_lines + 1 and total_height <= max_height * 1.15:
            return font, lines, line_height, spacing

    # Preserve the full headline even for long, valid source titles.
    for size in range(36, 11, -2):
        font = get_font("black", size)
        lines = _wrap_tokens(draw, tokens, font, max_width)
        line_height = _measure_text(draw, "ÁQ", font)[1]
        spacing = max(2, int(size * 0.08))
        if line_height * len(lines) + spacing * max(0, len(lines) - 1) <= max_height:
            return font, lines, line_height, spacing
    raise ValueError("O título não cabe na área disponível sem ser cortado.")


def _fit_paragraph(draw, text, font_key, max_width, max_height, max_lines, largest, smallest):
    clean_text = " ".join((text or "").split())

    for size in range(largest, smallest - 1, -2):
        font = get_font(font_key, size)
        lines = _wrap_text(draw, clean_text, font, max_width)
        line_height = _measure_text(draw, "Ág", font)[1]
        spacing = max(6, int(size * 0.18))
        total_height = line_height * len(lines) + spacing * max(0, len(lines) - 1)

        if len(lines) <= max_lines and total_height <= max_height:
            return font, lines, line_height, spacing

    font = get_font(font_key, smallest)
    lines = _wrap_text(draw, clean_text, font, max_width)[:max_lines]
    return font, lines, _measure_text(draw, "Ág", font)[1], max(6, int(smallest * 0.18))


def _draw_blurred_text_shadow(base_image, position, text, font, shadow_fill, offset, blur, spacing=0, align="left"):
    shadow_layer = Image.new("RGBA", base_image.size, (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow_layer)
    shadow_position = (position[0] + offset[0], position[1] + offset[1])
    shadow_draw.multiline_text(
        shadow_position,
        text,
        font=font,
        fill=shadow_fill,
        spacing=spacing,
        align=align,
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(blur))
    return Image.alpha_composite(base_image, shadow_layer)


def _draw_gradient_badge(width, height, radius, left_color=BADGE_LEFT, right_color=BADGE_RIGHT, border_color=BADGE_BORDER):
    badge = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gradient = Image.new("RGBA", (width, height))
    gradient_draw = ImageDraw.Draw(gradient)
    max_x = max(width - 1, 1)

    for x in range(width):
        mix = x / max_x
        color = tuple(
            int(left_color[index] * (1.0 - mix) + right_color[index] * mix)
            for index in range(4)
        )
        gradient_draw.line((x, 0, x, height), fill=color)

    mask = Image.new("L", (width, height), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=radius, fill=255)
    gradient.putalpha(mask)
    badge.alpha_composite(gradient)

    border = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    border_draw = ImageDraw.Draw(border)
    border_draw.rounded_rectangle(
        (0, 0, width - 1, height - 1),
        radius=radius,
        outline=border_color,
        width=2,
    )
    badge.alpha_composite(border)
    return badge


def _draw_brand_badge(base_image, text, x, y, align="left", use_shadow=True, font_size=34, compact=False):
    text = _normalize_text_value(text or "ATUALIDADE", uppercase=True)
    measure_draw = ImageDraw.Draw(base_image)
    font = get_font("medium", font_size)
    text_width, text_height = _measure_text(measure_draw, text, font)

    badge_height = 58 if compact else 68
    padding_x = 20 if compact else 24
    badge_width = min(max(140 if compact else 196, text_width + padding_x * 2), 340 if compact else 360)
    radius = 10 if compact else 12

    if align == "center":
        x = int(x - badge_width / 2)
    elif align == "right":
        x = x - badge_width

    if use_shadow:
        shadow_layer = Image.new("RGBA", base_image.size, (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow_layer)
        shadow_draw.rounded_rectangle(
            (x + 5, y + 8, x + badge_width + 5, y + badge_height + 8),
            radius=radius,
            fill=(0, 0, 0, 84),
        )
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(12))
        base_image = Image.alpha_composite(base_image, shadow_layer)

    badge = _draw_gradient_badge(badge_width, badge_height, radius)
    base_image.paste(badge, (x, y), badge)

    text_x = x + (badge_width - text_width) // 2
    text_y = y + (badge_height - text_height) // 2 - 3

    if use_shadow:
        base_image = _draw_blurred_text_shadow(
            base_image,
            (text_x, text_y),
            text,
            font,
            (0, 0, 0, 120),
            (2, 3),
            4,
        )

    draw = ImageDraw.Draw(base_image)
    draw.text((text_x, text_y), text, font=font, fill=PURE_WHITE)
    return base_image


def _draw_breaking_badge(base_image, text, x, y):
    text = _normalize_text_value(text or "ÚLTIMA HORA", uppercase=True)
    measure_draw = ImageDraw.Draw(base_image)
    font = get_font("bold", 26)
    text_width, text_height = _measure_text(measure_draw, text, font)

    badge_height = 48
    badge_width = text_width + 26
    radius = 8
    badge = _draw_gradient_badge(
        badge_width,
        badge_height,
        radius,
        left_color=(22, 171, 185, 245),
        right_color=(0, 199, 214, 245),
        border_color=(255, 255, 255, 40),
    )
    base_image.paste(badge, (x, y), badge)

    draw = ImageDraw.Draw(base_image)
    text_x = x + (badge_width - text_width) // 2
    text_y = y + (badge_height - text_height) // 2 - 2
    draw.text((text_x, text_y), text, font=font, fill=PURE_WHITE)
    return base_image


def _draw_relevance_icon(draw, level, left, top, size, color):
    """Ícone vetorial simples do nível, desenhado com formas PIL."""
    right = left + size
    middle_y = top + size / 2
    stroke = max(3, size // 9)
    if level == 1:  # coroa
        base_y = top + size * 0.78
        draw.polygon(
            [
                (left, top + size * 0.30),
                (left + size * 0.28, middle_y),
                (left + size * 0.5, top + size * 0.18),
                (left + size * 0.72, middle_y),
                (right, top + size * 0.30),
                (right - size * 0.06, base_y),
                (left + size * 0.06, base_y),
            ],
            fill=color,
        )
    elif level == 2:  # estrela de 5 pontas
        import math

        points = []
        for index in range(10):
            angle = -math.pi / 2 + index * math.pi / 5
            radius = size * 0.48 if index % 2 == 0 else size * 0.21
            points.append((left + size / 2 + radius * math.cos(angle), middle_y + radius * math.sin(angle)))
        draw.polygon(points, fill=color)
    elif level == 3:  # pessoas
        small = size * 0.30
        draw.ellipse((left, top + size * 0.16, left + small, top + size * 0.16 + small), fill=color)
        draw.ellipse((right - small, top + size * 0.16, right, top + size * 0.16 + small), fill=color)
        big = size * 0.40
        draw.ellipse((left + size * 0.3, top + size * 0.06, left + size * 0.3 + big, top + size * 0.06 + big), fill=color)
        draw.rounded_rectangle(
            (left, top + size * 0.58, right, top + size),
            radius=stroke,
            fill=color,
        )
    elif level == 4:  # jornal
        draw.rounded_rectangle((left, top + size * 0.14, right, top + size * 0.86), radius=stroke, outline=color, width=stroke)
        draw.line((left + size * 0.16, top + size * 0.36, right - size * 0.16, top + size * 0.36), fill=color, width=stroke)
        draw.line((left + size * 0.16, top + size * 0.56, right - size * 0.16, top + size * 0.56), fill=color, width=stroke)
        draw.line((left + size * 0.16, top + size * 0.72, right - size * 0.38, top + size * 0.72), fill=color, width=stroke)
    else:  # lupa
        radius = size * 0.32
        draw.ellipse(
            (left + size * 0.06, top + size * 0.06, left + size * 0.06 + radius * 2, top + size * 0.06 + radius * 2),
            outline=color,
            width=stroke,
        )
        draw.line(
            (left + size * 0.62, top + size * 0.62, right - size * 0.06, top + size * 0.94),
            fill=color,
            width=stroke + 1,
        )


def _draw_relevance_badge(base_image, level, lang, x, y, align="left", use_shadow=True, compact=True):
    """Badge horizontal (ícone + nome curto) na cor do nível."""
    level = int(level) if level else 0
    if level < 1 or level > 5:
        return base_image
    label = level_short(level, lang)
    measure_draw = ImageDraw.Draw(base_image)
    font = get_font("bold", 22 if compact else 26)
    text_width, text_height = _measure_text(measure_draw, label, font)

    badge_height = 46 if compact else 56
    icon_size = badge_height - 20
    gap = 8
    padding_x = 16 if compact else 20
    badge_width = icon_size + gap + text_width + padding_x * 2
    radius = badge_height // 2

    if align == "center":
        x = int(x - badge_width / 2)
    elif align == "right":
        x = x - badge_width

    if use_shadow:
        shadow_layer = Image.new("RGBA", base_image.size, (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow_layer)
        shadow_draw.rounded_rectangle(
            (x + 4, y + 7, x + badge_width + 4, y + badge_height + 7),
            radius=radius,
            fill=(0, 0, 0, 90),
        )
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(10))
        base_image = Image.alpha_composite(base_image, shadow_layer)

    background, text_fill = LEVEL_COLORS.get(level, ((86, 98, 106), (255, 255, 255)))
    pill = Image.new("RGBA", (badge_width, badge_height), (0, 0, 0, 0))
    pill_draw = ImageDraw.Draw(pill)
    pill_draw.rounded_rectangle((0, 0, badge_width, badge_height), radius=radius, fill=(*background, 242))
    pill_draw.rounded_rectangle((0, 0, badge_width, badge_height), radius=radius, outline=(255, 255, 255, 46), width=2)
    _draw_relevance_icon(pill_draw, level, padding_x - 2, (badge_height - icon_size) // 2, icon_size, text_fill)
    base_image.paste(pill, (x, y), pill)

    text_x = x + padding_x + icon_size + gap
    text_y = y + (badge_height - text_height) // 2 - 2
    draw = ImageDraw.Draw(base_image)
    draw.text((text_x, text_y), label, font=font, fill=text_fill)
    return base_image


def _draw_logo(base_image, lang, left=58, top=74, right=None, center_x=None, scale=1.0, use_shadows=True):
    top_text = "NOTÍCIAS" if lang == "pt" else "YESTERDAY'S"
    bottom_text = "DE ONTEM" if lang == "pt" else "NEWS"
    top_font = get_font("extra_bold_italic", int(74 * scale))
    # EN: a segunda linha (NEWS) e dominante no logo de referencia
    # (mais alta do que YESTERDAY'S); em PT mantem-se o tamanho atual.
    bottom_font = get_font("black_italic", int((90 if lang == "en" else 66) * scale))
    measure_draw = ImageDraw.Draw(base_image)
    top_width, top_height = _measure_text(measure_draw, top_text, top_font)
    bottom_width, bottom_height = _measure_text(measure_draw, bottom_text, bottom_font)
    clock_size = int(94 * scale)
    content_width = max(top_width + clock_size - int(20 * scale), bottom_width)

    logo_left = left
    if right is not None:
        logo_left = base_image.width - right - content_width
    elif center_x is not None:
        logo_left = int(center_x - (content_width / 2))

    if use_shadows:
        base_image = _draw_blurred_text_shadow(
            base_image,
            (logo_left, top),
            top_text,
            top_font,
            SHADOW,
            (int(4 * scale), int(8 * scale)),
            max(4, int(9 * scale)),
        )

    draw = ImageDraw.Draw(base_image)
    draw.text((logo_left, top), top_text, font=top_font, fill=LOGO_CYAN)

    clock_left = logo_left + top_width - int(20 * scale)
    clock_top = top - int(10 * scale)

    if use_shadows:
        shadow_layer = Image.new("RGBA", base_image.size, (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow_layer)
        shadow_draw.arc(
            (clock_left + int(5 * scale), clock_top + int(8 * scale), clock_left + clock_size + int(5 * scale), clock_top + clock_size + int(8 * scale)),
            start=210,
            end=35,
            fill=SHADOW,
            width=max(4, int(10 * scale)),
        )
        shadow_draw.line(
            (
                clock_left + clock_size * 0.52 + int(5 * scale),
                clock_top + clock_size * 0.28 + int(8 * scale),
                clock_left + clock_size * 0.52 + int(5 * scale),
                clock_top + clock_size * 0.56 + int(8 * scale),
            ),
            fill=SHADOW,
            width=max(4, int(9 * scale)),
        )
        shadow_draw.line(
            (
                clock_left + clock_size * 0.52 + int(5 * scale),
                clock_top + clock_size * 0.56 + int(8 * scale),
                clock_left + clock_size * 0.72 + int(5 * scale),
                clock_top + clock_size * 0.72 + int(8 * scale),
            ),
            fill=SHADOW,
            width=max(4, int(9 * scale)),
        )
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(max(4, int(8 * scale))))
        base_image = Image.alpha_composite(base_image, shadow_layer)

    draw = ImageDraw.Draw(base_image)
    draw.arc(
        (clock_left, clock_top, clock_left + clock_size, clock_top + clock_size),
        start=210,
        end=35,
        fill=LOGO_CYAN,
        width=max(4, int(8 * scale)),
    )
    draw.line(
        (
            clock_left + clock_size * 0.52,
            clock_top + clock_size * 0.28,
            clock_left + clock_size * 0.52,
            clock_top + clock_size * 0.56,
        ),
        fill=LOGO_CYAN,
        width=max(4, int(8 * scale)),
    )
    draw.line(
        (
            clock_left + clock_size * 0.52,
            clock_top + clock_size * 0.56,
            clock_left + clock_size * 0.72,
            clock_top + clock_size * 0.72,
        ),
        fill=LOGO_CYAN,
        width=max(4, int(8 * scale)),
    )

    # Espaco livre entre as duas linhas do logo (antes sobrepunham-se 8 px).
    bottom_top = top + top_height + int(12 * scale)
    if use_shadows:
        base_image = _draw_blurred_text_shadow(
            base_image,
            (logo_left + int(2 * scale), bottom_top),
            bottom_text,
            bottom_font,
            SHADOW,
            (int(4 * scale), int(8 * scale)),
            max(4, int(9 * scale)),
        )

    draw = ImageDraw.Draw(base_image)
    draw.text((logo_left + int(2 * scale), bottom_top), bottom_text, font=bottom_font, fill=PURE_WHITE)

    # Logo oficial Arquivo.pt (com a FCT) por baixo de "DE ONTEM" com
    # espacamento adequado. O logo e obrigatorio em todos os posts: se o
    # ficheiro nao existir, o render falha em voz alta em vez de produzir
    # em silencio uma imagem sem logos, que depois e aprovada e publicada
    # sem ninguem notar (5 nov 2026: re-renders locais sairam sem os
    # logos porque o ficheiro nao estava no diretorio de trabalho).
    arquivo_logo_path = os.path.join(os.path.dirname(__file__), "images", "logos", "arquivo_pt_full.png")
    if not os.path.exists(arquivo_logo_path):
        arquivo_logo_path = os.path.join(os.path.dirname(__file__), "site", "assets", "logos", "arquivo_pt_full.png")
    if not os.path.exists(arquivo_logo_path):
        raise FileNotFoundError(
            "Logo do Arquivo.pt em falta (nem images/logos/arquivo_pt_full.png nem site/assets/logos/arquivo_pt_full.png); render recusado para nao publicar um post sem logos"
        )

    if os.path.exists(arquivo_logo_path):
        try:
            arquivo_img = Image.open(arquivo_logo_path).convert("RGBA")
            target_w = int(210 * scale)
            aspect = arquivo_img.width / max(1, arquivo_img.height)
            target_h = int(target_w / aspect)
            arquivo_resized = arquivo_img.resize((target_w, target_h), Image.Resampling.LANCZOS)

            arquivo_x = logo_left + int(4 * scale)
            # Espaco aumentado entre o "Noticias de Ontem" e o logo do Arquivo.pt (20px)
            arquivo_y = bottom_top + bottom_height + int(20 * scale)

            if use_shadows:
                shadow_layer = Image.new("RGBA", base_image.size, (0, 0, 0, 0))
                alpha = arquivo_resized.split()[3]
                black_fill = Image.new("RGBA", arquivo_resized.size, SHADOW)
                shadow_layer.paste(black_fill, (arquivo_x + int(3 * scale), arquivo_y + int(5 * scale)), alpha)
                shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(max(3, int(5 * scale))))
                base_image = Image.alpha_composite(base_image, shadow_layer)

            base_image.paste(arquivo_resized, (arquivo_x, arquivo_y), arquivo_resized)
        except Exception as exc:
            raise RuntimeError(f"Nao foi possivel desenhar o logo do Arquivo.pt: {exc}") from exc

    return base_image


def _draw_year_tag(base_image, year, x, y, align="left", use_shadow=True, font_size=28, lang="pt"):
    if not year:
        return base_image, 0
    text = f"{'IN' if lang == 'en' else 'EM'} {year}"
    font = get_font("bold", font_size)
    draw = ImageDraw.Draw(base_image)
    text_width, text_height = _measure_text(draw, text, font)
    
    draw_x = x
    if align == "center":
        draw_x = x - text_width // 2
    elif align == "right":
        draw_x = x - text_width
        
    if use_shadow:
        base_image = _draw_blurred_text_shadow(
            base_image,
            (draw_x, y),
            text,
            font,
            SHADOW,
            (2, 4),
            5,
        )
    
    draw = ImageDraw.Draw(base_image)
    draw.text(
        (draw_x, y),
        text,
        font=font,
        fill=TITLE_HIGHLIGHT,
        stroke_width=2,
        stroke_fill=(0, 0, 0, 185),
    )
    return base_image, text_height


def _draw_title(
    base_image,
    title,
    highlight_text,
    x,
    y,
    max_width,
    max_height,
    align="left",
    base_fill=PURE_WHITE,
    highlight_fill=TITLE_HIGHLIGHT,
    use_shadow=True,
    shadow_fill=SHADOW,
    largest=100,
    smallest=60,
    max_lines=4,
    shadow_offset=(6, 10),
    shadow_blur=12,
):
    measure_draw = ImageDraw.Draw(base_image)
    font, lines, line_height, spacing = _fit_title(
        measure_draw,
        title,
        highlight_text,
        max_width,
        max_height,
        max_lines=max_lines,
        largest=largest,
        smallest=smallest,
    )

    current_y = y
    for line in lines:
        line_text = " ".join(token["text"] for token in line)
        line_width, _ = _measure_text(measure_draw, line_text, font)
        cursor_x = x
        if align == "center":
            cursor_x = x + (max_width - line_width) // 2
        elif align == "right":
            cursor_x = x + max_width - line_width

        if use_shadow:
            base_image = _draw_blurred_text_shadow(
                base_image,
                (cursor_x, current_y),
                line_text,
                font,
                shadow_fill,
                shadow_offset,
                shadow_blur,
            )

        draw = ImageDraw.Draw(base_image)
        running_x = cursor_x
        for index, token in enumerate(line):
            fill = highlight_fill if token["highlight"] else base_fill
            stroke_width = 2 if token["highlight"] else 0
            stroke_fill = (0, 0, 0, 175)
            draw.text(
                (running_x, current_y),
                token["text"],
                font=font,
                fill=fill,
                stroke_width=stroke_width,
                stroke_fill=stroke_fill,
            )
            token_width, _ = _measure_text(draw, token["text"], font)
            running_x += token_width
            if index < len(line) - 1:
                space_width, _ = _measure_text(draw, " ", font)
                running_x += space_width

        current_y += line_height + spacing

    return base_image, current_y - y


def _draw_description(base_image, description, lang, x, y, max_width, max_height, align="left", use_shadow=True):
    description = _normalize_text_value(description)
    if not description or max_height < 40:
        return base_image

    fallback = (
        "Breve descrição com detalhes adicionais para atrair o público jovem."
        if lang == "pt"
        else "Short description with extra details to attract a younger audience."
    )
    fallback = _normalize_text_value(fallback)
    measure_draw = ImageDraw.Draw(base_image)
    font, lines, line_height, spacing = _fit_paragraph(
        measure_draw,
        description,
        "regular",
        max_width,
        max_height,
        max_lines=3,
        largest=58,
        smallest=42,
    )

    current_y = y
    for line in lines:
        line_width, _ = _measure_text(measure_draw, line, font)
        text_x = x
        if align == "center":
            text_x = x + (max_width - line_width) // 2
        elif align == "right":
            text_x = x + max_width - line_width

        if use_shadow:
            base_image = _draw_blurred_text_shadow(
                base_image,
                (text_x, current_y),
                line,
                font,
                (0, 0, 0, 120),
                (2, 4),
                5,
            )

        draw = ImageDraw.Draw(base_image)
        draw.text((text_x, current_y), line, font=font, fill=BODY_CYAN)
        current_y += line_height + spacing

    return base_image


def _draw_footer(base_image, lang, use_shadow=True):
    footer = "LÊ A DESCRIÇÃO" if lang == "pt" else "READ THE DESCRIPTION"
    font = get_font("medium", 26)
    x = 62
    y = base_image.height - 86

    if use_shadow:
        base_image = _draw_blurred_text_shadow(
            base_image,
            (x, y),
            footer,
            font,
            (0, 0, 0, 110),
            (2, 3),
            4,
        )

    draw = ImageDraw.Draw(base_image)
    draw.text((x, y), footer, font=font, fill=BODY_CYAN)
    return base_image


def _clamp_box(box, width, height):
    x1, y1, x2, y2 = box
    return (
        max(0, min(int(x1), width - 1)),
        max(0, min(int(y1), height - 1)),
        max(1, min(int(x2), width)),
        max(1, min(int(y2), height)),
    )


def _region_stats(image, box):
    x1, y1, x2, y2 = _clamp_box(box, image.width, image.height)
    if x2 <= x1 or y2 <= y1:
        return {"mean": 0.0, "stddev": 0.0, "edge": 0.0}

    crop = image.crop((x1, y1, x2, y2)).convert("L")
    base_stat = ImageStat.Stat(crop)
    edge_stat = ImageStat.Stat(crop.filter(ImageFilter.FIND_EDGES))
    return {
        "mean": float(base_stat.mean[0]),
        "stddev": float(base_stat.stddev[0]),
        "edge": float(edge_stat.mean[0]),
    }


def _safe_score(value, low, high, invert=False):
    if high <= low:
        return 0.5
    ratio = (value - low) / (high - low)
    ratio = max(0.0, min(1.0, ratio))
    return 1.0 - ratio if invert else ratio


TEXT_ZONES_BY_LAYOUT = {
    "template_1": [(48, 760, 1040, 1250)],
    "template_2": [(76, 270, 1004, 720)],
    "template_3": [(70, 885, 1010, 1285)],
    "breaking": [(76, 330, 1004, 1165)],
}


def _box_area(box):
    x1, y1, x2, y2 = box
    return max(0, x2 - x1) * max(0, y2 - y1)


def _intersect_area(a, b):
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    return _box_area((max(ax1, bx1), max(ay1, by1), min(ax2, bx2), min(ay2, by2)))


def _expand_box(box, width, height, ratio=0.18):
    x1, y1, x2, y2 = box
    pad_x = int((x2 - x1) * ratio)
    pad_y = int((y2 - y1) * ratio)
    return _clamp_box((x1 - pad_x, y1 - pad_y, x2 + pad_x, y2 + pad_y), width, height)


def _detect_face_boxes(image):
    try:
        import cv2
    except Exception:
        return []

    try:
        rgb = np.array(image.convert("RGB"))
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        gray = cv2.equalizeHist(gray)

        cascade_names = [
            "haarcascade_frontalface_default.xml",
            "haarcascade_frontalface_alt2.xml",
            "haarcascade_profileface.xml",
        ]
        boxes = []
        for name in cascade_names:
            cascade_path = os.path.join(cv2.data.haarcascades, name)
            detector = cv2.CascadeClassifier(cascade_path)
            if detector.empty():
                continue
            for x, y, w, h in detector.detectMultiScale(
                gray,
                scaleFactor=1.08,
                minNeighbors=4,
                minSize=(56, 56),
            ):
                boxes.append(_expand_box((int(x), int(y), int(x + w), int(y + h)), image.width, image.height))

        deduped = []
        for box in sorted(boxes, key=_box_area, reverse=True):
            if all(_intersect_area(box, existing) / max(1, _box_area(box)) < 0.55 for existing in deduped):
                deduped.append(box)
        return deduped[:8]
    except Exception:
        return []


def _face_text_overlap_score(face_boxes, text_zones):
    if not face_boxes:
        return 0.0
    score = 0.0
    for face in face_boxes:
        face_area = max(1, _box_area(face))
        for zone in text_zones:
            intersection = _intersect_area(face, zone)
            if intersection:
                score += intersection / face_area
    return score


def _relative_luminance(rgb):
    """Luminancia relativa WCAG de uma cor RGB (0-255 por canal)."""

    def channel(value):
        value = value / 255.0
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(value) for value in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast_ratio(luminance_a, luminance_b):
    """Racio de contraste WCAG entre duas luminancias relativas."""
    lighter = max(luminance_a, luminance_b)
    darker = min(luminance_a, luminance_b)
    return (lighter + 0.05) / (darker + 0.05)


# Cor do titulo de cada template, a mesma usada no render.
_TITLE_FILL_BY_LAYOUT = {
    "template_1": PURE_WHITE[:3],
    "template_2": PURE_WHITE[:3],
    "template_3": PURE_WHITE[:3],
}

# Preparacao do fundo de cada template (o fade aplicado no render).
_PREPARE_BACKGROUND_BY_LAYOUT = {
    "template_1": _prepare_template_1_background,
    "template_2": _prepare_template_2_background,
    "template_3": _prepare_template_3_background,
}

# Contraste minimo WCAG AA para texto grande (titulos), medido no decil
# adverso da zona de texto ja com o fade do template aplicado: o decil mais
# escuro para texto preto e o decil mais claro para texto branco.
_MIN_TEXT_CONTRAST = 3.0


def _layout_text_contrast(layout_name, background_image):
    """Contraste do titulo de um template contra a sua zona de texto, medido
    depois de aplicar o fade do proprio template ao fundo. Devolve None
    quando nao for possivel medir (nesse caso o template nao e vetado)."""
    prepare = _PREPARE_BACKGROUND_BY_LAYOUT.get(layout_name)
    zones = TEXT_ZONES_BY_LAYOUT.get(layout_name)
    fill = _TITLE_FILL_BY_LAYOUT.get(layout_name)
    if prepare is None or not zones or fill is None or background_image is None:
        return None
    try:
        faded = prepare(background_image, None, TARGET_SIZE).convert("RGB")
        zone = _clamp_box(zones[0], faded.width, faded.height)
        crop = faded.crop(zone).convert("L")
        values = np.array(crop, dtype=float)
        if values.size == 0:
            return None
        # Texto branco falha nas zonas claras; texto preto nas zonas escuras.
        percentile = 90 if _relative_luminance(fill) > 0.5 else 10
        worst = float(np.percentile(values, percentile))
        return _contrast_ratio(
            _relative_luminance((worst, worst, worst)),
            _relative_luminance(fill),
        )
    except Exception:
        return None


def resolve_layout_name(layout_name, layout_preference="", background_image=None, breaking_candidate=False):
    normalized_direct = (layout_name or "").strip().lower()
    if normalized_direct and normalized_direct != "auto":
        normalized_direct = normalized_direct.replace("-", "_")
        if normalized_direct in SUPPORTED_LAYOUTS:
            return normalized_direct

    preference = (layout_preference or "").strip().lower().replace("-", "_")

    if background_image is None:
        if breaking_candidate:
            return "breaking"
        # Sem foto, o fundo de recurso e escuro e todos os templates usam
        # titulo branco, por isso a preferencia vale como nos outros.
        return preference if preference in SUPPORTED_LAYOUTS else "template_1"

    top_center = _region_stats(background_image, (160, 110, 920, 565))
    bottom_left = _region_stats(background_image, (40, 760, 650, 1260))
    bottom_center = _region_stats(background_image, (170, 850, 920, 1250))

    scores = {
        "template_1": 0.58,
        "template_2": 0.30,
        "template_3": 0.56,
    }

    scores["template_1"] += _safe_score(bottom_left["mean"], 65, 150, invert=True) * 0.26
    scores["template_1"] += _safe_score(bottom_left["edge"], 18, 56, invert=True) * 0.18

    scores["template_2"] += _safe_score(top_center["edge"], 16, 48, invert=True) * 0.28
    scores["template_2"] += _safe_score(top_center["mean"], 85, 190) * 0.14
    scores["template_2"] += _safe_score(top_center["stddev"], 10, 60, invert=True) * 0.08

    scores["template_3"] += _safe_score(bottom_center["mean"], 55, 138, invert=True) * 0.26
    scores["template_3"] += _safe_score(bottom_center["edge"], 18, 58, invert=True) * 0.20

    if top_center["edge"] > 32 or top_center["stddev"] > 45:
        scores["template_2"] -= 0.32

    if preference in scores:
        scores[preference] += 0.0 if preference == "template_2" else 0.18

    face_boxes = _detect_face_boxes(background_image)
    if face_boxes:
        for layout, zones in TEXT_ZONES_BY_LAYOUT.items():
            if layout not in scores:
                continue
            overlap = _face_text_overlap_score(face_boxes, zones)
            if overlap > 0:
                scores[layout] -= 3.5 + (overlap * 5.0)

        if breaking_candidate:
            breaking_overlap = _face_text_overlap_score(face_boxes, TEXT_ZONES_BY_LAYOUT["breaking"])
            if breaking_overlap <= 0.015:
                return "breaking"
    elif breaking_candidate:
        return "breaking"

    # Veto de legibilidade: a escolha tem de ser feita sobre o fundo tal
    # como fica depois do fade do template, nao sobre a foto em bruto. O
    # template_2 escurece a zona do titulo com um fade preto e so depois
    # desenha o titulo a preto; medir so a foto em bruto nao deteta isso.
    # Um template vetado nunca e escolhido, mesmo que ganhe na pontuacao.
    eligible = {}
    for layout in scores:
        text_contrast = _layout_text_contrast(layout, background_image)
        if text_contrast is None or text_contrast >= _MIN_TEXT_CONTRAST:
            eligible[layout] = scores[layout]
        else:
            print(
                f"[layout] {layout} vetado: contraste {text_contrast:.2f} "
                f"< {_MIN_TEXT_CONTRAST} na zona de texto."
            )
    if eligible:
        return max(eligible, key=lambda k: eligible[k])
    return max(scores, key=lambda k: scores[k])


def render_template_1(
    category,
    title,
    description,
    highlight_text,
    lang,
    background_image=None,
    template_path=None,
    text_shadows=True,
    year=None,
    relevance_level=None,
):
    canvas = _prepare_template_1_background(background_image, template_path, TARGET_SIZE)
    canvas = _draw_logo(canvas, lang, use_shadows=True)
    canvas = _draw_brand_badge(canvas, category, 58, 790, use_shadow=text_shadows)
    if relevance_level:
        measure_draw = ImageDraw.Draw(canvas)
        category_font = get_font("medium", 34)
        category_width, _ = _measure_text(measure_draw, _normalize_text_value(category, uppercase=True), category_font)
        category_badge_width = min(max(196, category_width + 48), 360)
        canvas = _draw_relevance_badge(canvas, relevance_level, lang, 58 + category_badge_width + 14, 790 + 6, align="left", use_shadow=text_shadows)
    canvas, title_height = _draw_title(
        canvas,
        title,
        highlight_text,
        58,
        878,
        948,
        212,
        align="left",
        base_fill=PURE_WHITE,
        highlight_fill=TITLE_HIGHLIGHT,
        use_shadow=text_shadows,
        largest=100,
        smallest=60,
        max_lines=4,
    )
    year_height = 0
    if year:
        canvas, year_height = _draw_year_tag(canvas, year, 58, 878 + title_height + 12, align="left", use_shadow=text_shadows, lang=lang)
    
    description_top = 878 + title_height + 12 + (year_height + 28 if year_height else 28)
    footer_top = canvas.height - 86
    show_footer = description_top + 150 < footer_top
    description_limit = footer_top - 42 if show_footer else canvas.height - 30
    description_max_height = max(92, description_limit - description_top)
    canvas = _draw_description(canvas, description, lang, 62, description_top, 930, description_max_height, use_shadow=text_shadows)
    if show_footer:
        canvas = _draw_footer(canvas, lang, use_shadow=text_shadows)
    return canvas


def render_template_2(category, title, description, highlight_text, lang, background_image=None, template_path=None, year=None, relevance_level=None):
    del description
    canvas = _prepare_template_2_background(background_image, template_path, TARGET_SIZE)
    canvas = _draw_logo(canvas, lang, use_shadows=True)
    canvas = _draw_brand_badge(canvas, category, TARGET_SIZE[0] - 58, 74, align="right", use_shadow=True, compact=True, font_size=30)
    canvas, title_height = _draw_title(
        canvas,
        title,
        highlight_text,
        92,
        280,
        896,
        360,
        align="center",
        base_fill=PURE_WHITE,
        highlight_fill=TITLE_HIGHLIGHT,
        use_shadow=True,
        shadow_offset=(4, 8),
        shadow_blur=9,
        largest=84,
        smallest=52,
        max_lines=5,
    )
    year_height = 0
    if year:
        canvas, year_height = _draw_year_tag(canvas, year, TARGET_SIZE[0] // 2, 280 + title_height + 16, align="center", use_shadow=False, lang=lang)
    if relevance_level:
        canvas = _draw_relevance_badge(
            canvas,
            relevance_level,
            lang,
            TARGET_SIZE[0] // 2,
            280 + title_height + 16 + year_height + 16,
            align="center",
            use_shadow=False,
        )
    return canvas


def render_template_3(category, title, description, highlight_text, lang, background_image=None, template_path=None, year=None, relevance_level=None):
    del description
    canvas = _prepare_template_3_background(background_image, template_path, TARGET_SIZE)
    canvas = _draw_logo(canvas, lang, use_shadows=True)

    rel_level = int(relevance_level) if relevance_level else 0
    if 1 <= rel_level <= 5:
        cat_text = _normalize_text_value(category or ("ATUALIDADE" if lang == "pt" else "NEWS"), uppercase=True)
        measure_draw = ImageDraw.Draw(canvas)
        cat_font = get_font("medium", 28)
        cat_tw, _ = _measure_text(measure_draw, cat_text, cat_font)
        cat_badge_w = min(max(140, cat_tw + 40), 340)

        rel_label = level_short(rel_level, lang)
        rel_font = get_font("bold", 22)
        rel_tw, _ = _measure_text(measure_draw, rel_label, rel_font)
        rel_badge_w = 26 + 8 + rel_tw + 32

        badge_gap = 14
        total_w = cat_badge_w + badge_gap + rel_badge_w
        start_x = (TARGET_SIZE[0] - total_w) // 2

        canvas = _draw_brand_badge(canvas, category, start_x, 910, align="left", use_shadow=True, compact=True, font_size=28)
        canvas = _draw_relevance_badge(canvas, rel_level, lang, start_x + cat_badge_w + badge_gap, 910 + 6, align="left", use_shadow=True, compact=True)
    else:
        canvas = _draw_brand_badge(canvas, category, TARGET_SIZE[0] // 2, 910, align="center", use_shadow=True, compact=True, font_size=28)

    canvas, title_height = _draw_title(
        canvas,
        title,
        highlight_text,
        94,
        978,
        892,
        280,
        align="center",
        base_fill=PURE_WHITE,
        highlight_fill=TITLE_HIGHLIGHT,
        use_shadow=True,
        largest=76,
        smallest=48,
        max_lines=5,
        shadow_offset=(4, 8),
        shadow_blur=9,
    )
    year_height = 0
    if year:
        canvas, year_height = _draw_year_tag(canvas, year, TARGET_SIZE[0] // 2, 978 + title_height + 14, align="center", use_shadow=True, lang=lang)
    return canvas


def render_breaking_template(category, title, description, highlight_text, lang, background_image=None, template_path=None, year=None, relevance_level=None):
    del description
    canvas = _prepare_breaking_background(background_image, template_path, TARGET_SIZE)
    canvas = _draw_logo(canvas, lang, use_shadows=True)

    breaking_text = "ÚLTIMA HORA" if lang == "pt" else "BREAKING"
    measure_draw = ImageDraw.Draw(canvas)
    break_font = get_font("bold", 26)
    break_text_width, break_text_height = _measure_text(measure_draw, breaking_text, break_font)
    break_width = break_text_width + 26

    show_main_category = bool(category and category.strip() and category.strip().upper() not in {"NEWS", "ATUALIDADE"})
    main_width = 0
    badge_gap = 18
    if show_main_category:
        category_font = get_font("medium", 24)
        main_text_width, _ = _measure_text(measure_draw, category.upper().strip(), category_font)
        main_width = min(max(140, main_text_width + 40), 300)

    total_badges_width = break_width + (badge_gap + main_width if show_main_category else 0)
    badges_left = (TARGET_SIZE[0] - total_badges_width) // 2
    badge_top = 308 if relevance_level else 336

    canvas = _draw_breaking_badge(canvas, breaking_text, badges_left, badge_top)
    if show_main_category:
        canvas = _draw_brand_badge(
            canvas,
            category,
            badges_left + break_width + badge_gap,
            badge_top - 2,
            align="left",
            use_shadow=False,
            compact=True,
            font_size=24,
        )

    title_start_y = 424
    if relevance_level:
        # A linha de badges tem 58 px de altura (badge da categoria compacto);
        # deixar 16 px de folga antes da pílula de relevância.
        relevance_y = badge_top + 56 + 16
        canvas = _draw_relevance_badge(
            canvas,
            relevance_level,
            lang,
            TARGET_SIZE[0] // 2,
            relevance_y,
            align="center",
            use_shadow=False,
        )
        title_start_y = relevance_y + 46 + 20

    canvas, title_height = _draw_title(
        canvas,
        title,
        highlight_text,
        92,
        title_start_y,
        896,
        730,
        align="center",
        base_fill=PURE_WHITE,
        highlight_fill=TITLE_HIGHLIGHT,
        use_shadow=False,
        largest=82,
        smallest=54,
        max_lines=7,
    )
    if year:
        canvas, _ = _draw_year_tag(canvas, year, TARGET_SIZE[0] // 2, title_start_y + title_height + 18, align="center", use_shadow=False, lang=lang)
    return canvas


def _editorial_illustration(category, title):
    """Create an abstract, clearly attributed fallback when no photo is available."""
    import hashlib

    seed = int.from_bytes(hashlib.sha256(str(title).encode("utf-8")).digest()[:8], "big")
    palettes = {
        "POLÍTICA": (38, 77, 104), "ECONOMIA": (30, 95, 88),
        "DESPORTO": (46, 86, 70), "CULTURA": (94, 58, 102),
        "CIÊNCIA": (42, 75, 120), "SAÚDE": (37, 91, 103),
        "SOCIEDADE": (78, 70, 105), "MUNDO": (48, 71, 108),
    }
    base = palettes.get(str(category).upper(), (40, 77, 96))
    width, height = 540, 675
    yy, xx = np.mgrid[0:height, 0:width]
    light = np.clip(1.0 - ((xx - width * .30) / width) ** 2
                    - ((yy - height * .20) / height) ** 2, 0, 1)
    rng = np.random.default_rng(seed)
    grain = rng.normal(0, 2.0, (height, width))
    pixels = np.stack([np.clip(12 + c * (.35 + .65 * light) + grain, 0, 255)
                       for c in base], axis=-1).astype("uint8")
    canvas = Image.fromarray(pixels, "RGB").convert("RGBA")
    overlay = Image.new("RGBA", canvas.size)
    draw = ImageDraw.Draw(overlay)
    offset = int(seed % 80)
    for n in range(16):
        x = width * .56 + n * 12 + offset
        draw.arc((x - 185, -100 + n * 6, x + 135, 340 + n * 9),
                 70, 255, fill=(110, 211, 221, 35), width=2)
    canvas = Image.alpha_composite(canvas, overlay)
    return canvas.convert("RGB").resize(TARGET_SIZE, Image.Resampling.LANCZOS)


def create_image_with_text(
    category_to_draw,
    title_to_draw,
    lang,
    template_path="template.jpg",
    overlay_path=None,
    output_path="output.jpg",
    description_to_draw="",
    highlight_text="",
    layout_name="auto",
    background_query=None,
    google_cse_api_key=None,
    google_cse_id=None,
    background_image=None,
    layout_preference="",
    breaking_candidate=False,
    manual_background_url="",
    exclude_background_urls=None,
    return_details=False,
    year=None,
    relevance_level=None,
    **kwargs,
):
    del overlay_path

    title_to_draw = _normalize_text_value(title_to_draw or "Título principal")
    category_to_draw = _normalize_text_value(category_to_draw or ("ATUALIDADE" if lang == "pt" else "NEWS"), uppercase=True)
    description_to_draw = _normalize_text_value(description_to_draw)
    highlight_text = _normalize_text_value(highlight_text)
    background_query = _normalize_text_value(background_query)

    if _is_redundant_description(title_to_draw, description_to_draw):
        description_to_draw = ""

    if relevance_level is None:
        relevance_level = DEFAULT_LEVEL
    else:
        try:
            relevance_level = int(relevance_level)
            if not (1 <= relevance_level <= 5):
                relevance_level = DEFAULT_LEVEL
        except (TypeError, ValueError):
            relevance_level = DEFAULT_LEVEL

    # Limpar dinamicamente o ano do final do título para evitar duplicações
    if year:
        year_str = str(year).strip()
        pattern = re.compile(rf"\s+(?:em|in)?\s*{year_str}\s*$", re.IGNORECASE)
        title_to_draw = pattern.sub("", title_to_draw).strip()

    background_source_url = ""

    if background_image is None:
        for candidate in _background_search_candidates(title_to_draw, background_query, category_to_draw):
            background_image, background_source_url = fetch_background_image(
                candidate,
                lang,
                target_size=TARGET_SIZE,
                manual_url=manual_background_url,
                exclude_urls=exclude_background_urls,
                story_title=title_to_draw,
            )
            if background_image is not None:
                break
        if background_image is None:
            background_image = _editorial_illustration(category_to_draw, title_to_draw)
            background_source_url = "generated:editorial-illustration-v1"
            print(f"[{lang}] Sem fotografia disponível. A usar uma ilustração editorial identificada.")

    resolved_layout = resolve_layout_name(
        layout_name=layout_name,
        layout_preference=layout_preference,
        background_image=background_image,
        breaking_candidate=breaking_candidate,
    )

    # Guardar a fotografia de fundo original (sem texto) para o site gerar o
    # banner do carrossel e as imagens dos cartões a partir dela.
    background_local_path = ""
    if background_image is not None and output_path:
        try:
            review_dir = os.path.dirname(os.path.abspath(output_path))
            backgrounds_dir = os.path.join(os.path.dirname(os.path.dirname(review_dir)), "backgrounds")
            os.makedirs(backgrounds_dir, exist_ok=True)
            background_local_path = os.path.join(
                backgrounds_dir,
                f"{os.path.splitext(os.path.basename(output_path))[0]}-fundo.jpg",
            ).replace(os.sep, "/")
            background_image.convert("RGB").save(background_local_path, quality=92)
        except Exception as exc:
            print(f"[{lang}] Nao foi possivel guardar a foto de fundo: {exc}")
            background_local_path = ""

    if resolved_layout == "template_4":
        resolved_layout = "template_1"

    if resolved_layout == "template_1":
        rendered = render_template_1(
            category_to_draw,
            title_to_draw,
            description_to_draw,
            highlight_text,
            lang,
            background_image=background_image,
            template_path=template_path,
            text_shadows=True,
            year=year,
            relevance_level=relevance_level,
        )
    elif resolved_layout == "template_2":
        rendered = render_template_2(
            category_to_draw,
            title_to_draw,
            description_to_draw,
            highlight_text,
            lang,
            background_image=background_image,
            template_path=template_path,
            year=year,
            relevance_level=relevance_level,
        )
    elif resolved_layout == "template_3":
        rendered = render_template_3(
            category_to_draw,
            title_to_draw,
            description_to_draw,
            highlight_text,
            lang,
            background_image=background_image,
            template_path=template_path,
            year=year,
            relevance_level=relevance_level,
        )
    elif resolved_layout == "breaking":
        rendered = render_breaking_template(
            category_to_draw,
            title_to_draw,
            description_to_draw,
            highlight_text,
            lang,
            background_image=background_image,
            template_path=template_path,
            year=year,
            relevance_level=relevance_level,
        )
    else:
        raise ValueError(f"Layout não suportado: {resolved_layout}")

    rendered.convert("RGB").save(output_path, quality=95)

    if return_details:
        return {
            "output_path": output_path,
            "background_source_url": background_source_url,
            "background_query": background_query,
            "resolved_layout": resolved_layout,
            "background_local_path": background_local_path,
        }

    return output_path

