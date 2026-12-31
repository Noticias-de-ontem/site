import json
import sqlite3
import os
import random
import re
import shutil
import sys
import unicodedata
import gzip
import hashlib
import html
import math
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

import requests
from archive_news_index import (ArchiveNewsIndex, INDEX_DATE_PROVENANCE, canonical_article_url,
                                retry_time, verified_index_date)
from archive_page import extract_article, iso_day
from archive_routes import date_hint, indexed_captures, other_captures
from build_arquivo_cdxj_index import NEWS_DOMAINS, NEWS_DOMAIN_HOST_ALIASES

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from archive_storage import (
    block_id_for_month_day,
    load_block,
    save_block,
)
from imgbb_registry import register_imgbb_upload
from nvidia_client import DEFAULT_NVIDIA_MODEL, NvidiaKeyPool, load_nvidia_api_keys
from post_templates import create_image_with_text as render_post_image
from http_cache import cached_get

# The automatic mode requires a recorded successful human trial.
from editorial_approval import approval_mode

AUTO_APPROVAL_ENABLED = approval_mode() in {"partial", "autonomous"}

# The publisher may request PT and EN for the same slot in one run. Cache the
# independent reserve check for that process only so the pair does not consume
# two provider calls. It is intentionally not persisted across runs.
_PUBLICATION_REVALIDATION_CACHE = {}


def _independent_publication_verifier(option, edition):
    """Run the same independent reviewer used by the approval workflow."""
    key = (edition.isoformat(), str(option.get("article_url") or ""))
    if key in _PUBLICATION_REVALIDATION_CACHE:
        return _PUBLICATION_REVALIDATION_CACHE[key]
    from scripts.approve_editorial_day import refresh

    verified = 0 in set(refresh([option], edition))
    result = {"verified": verified,
              "reason": "independent publication review passed" if verified else "independent publication review rejected"}
    _PUBLICATION_REVALIDATION_CACHE[key] = result
    return result

EDITORIAL_PROFILE = Path(__file__).with_name("perfil_editorial_pt.txt").read_text(encoding="utf-8").strip()
EDITORIAL_PROFILE_EN = Path(__file__).with_name("perfil_editorial_en.txt").read_text(encoding="utf-8").strip()
CONDITIONAL_EDITORIAL_PROFILE = Path(__file__).with_name("perfil_editorial_condicional_pt.txt").read_text(encoding="utf-8").strip()


def get_editorial_profile(lang="pt"):
    return EDITORIAL_PROFILE_EN if str(lang).lower() == "en" else EDITORIAL_PROFILE

_SOCIAL_CTA = {
    ("instagram", "pt"): "\U0001f517 L\u00ea a not\u00edcia completa no link da bio.",
    ("instagram", "en"): "\U0001f517 Read the full story at the link in bio.",
    ("facebook", "pt"): "\U0001f517 L\u00ea a not\u00edcia completa no site no sobre do perfil.",
    ("facebook", "en"): "\U0001f517 Read the full story on our website (see About section).",
}
_CTA_STRIP_RE = __import__('re').compile(
    r"\U0001f517\s*(?:L\u00ea|Le|Read|See)\s+[^\n]{0,120}", __import__('re').IGNORECASE
)


def replace_social_cta(caption: str, platform: str, lang: str) -> str:
    """Remove any existing CTA from caption and append the canonical one."""
    cleaned = _CTA_STRIP_RE.sub("", caption or "").strip()
    cta = _SOCIAL_CTA.get((platform.lower(), lang.lower()), "")
    return f"{cleaned}\n\n{cta}".strip() if cta else cleaned


IG_CREDENTIALS = {
    "pt": {
        "token": os.environ.get("IG_ACCESS_TOKEN_PT") or os.environ.get("IG_ACCESS_TOKEN"),
        "user_id": os.environ.get("IG_USER_ID_PT") or os.environ.get("IG_USER_ID"),
    },
    "en": {
        "token": os.environ.get("IG_ACCESS_TOKEN_EN") or os.environ.get("IG_ACCESS_TOKEN"),
        "user_id": os.environ.get("IG_USER_ID_EN") or os.environ.get("IG_USER_ID"),
    },
}


api_keys = load_nvidia_api_keys()
NVIDIA_MODEL = os.environ.get("NVIDIA_MODEL", DEFAULT_NVIDIA_MODEL)
nvidia_pool = NvidiaKeyPool(api_keys)
if api_keys:
    nvidia_pool.current_index = random.randint(0, len(api_keys) - 1)

def get_current_key_info():
    return nvidia_pool.get_current_key_info()

def save_key_status_to_file():
    nvidia_pool.save_key_status_to_file()


save_key_status_to_file()

def rotate_nvidia_client():
    return nvidia_pool.rotate()


def copy_image_reference_to_path(image_url, output_path, timeout=30, retries=3):
    """Copia uma imagem (URL ou caminho local) para output_path.
    URLs: timeout de 30 s por tentativa e ate `retries` tentativas, com 5 s
    de espera entre elas. O ImgBB tem latencia variavel e o limite anterior
    de 10 s sem retry deitou abaixo um post aprovado em 2026-10-29, pelo
    que a falha so e definitiva depois de esgotadas as tentativas. Se a
    ultima tentativa falhar com excecao, ela e propagada para o chamador
    registar o erro; um estado HTTP diferente de 200 devolve False."""
    if not image_url:
        return False
    mirror_match = re.search(r"/images/approved/([^/?#]+)$", str(image_url))
    if mirror_match:
        local_mirror = os.path.join("site", "images", "approved", mirror_match.group(1))
        if os.path.isfile(local_mirror):
            shutil.copyfile(local_mirror, output_path)
            return True
    if re.match(r"^https?://", image_url, flags=re.IGNORECASE):
        import time as _time
        last_exc = None
        for _attempt in range(1, retries + 1):
            try:
                img_response = requests.get(image_url, timeout=timeout)
                if img_response.status_code == 200:
                    with open(output_path, "wb") as f:
                        f.write(img_response.content)
                    return True
            except Exception as exc:
                last_exc = exc
            if _attempt < retries:
                _time.sleep(5)
        if last_exc is not None:
            raise last_exc
        return False

    local_path = image_url.replace("/", os.sep)
    if os.path.exists(local_path):
        shutil.copyfile(local_path, output_path)
        return True
    return False


def site_preview_matches_repo(public_url, timeout=30):
    """Compara os bytes que o site serve para uma preview aprovada com o
    ficheiro do checkout do repo. Devolve True se forem identicos, False
    se diferirem (ou o download falhar) e None se nao for uma preview do
    site ou o ficheiro local nao existir. Serve para detetar a corrida
    entre o push da preview e o deploy do Pages: o Instagram vai buscar
    a imagem ao URL do site no instante da publicacao, e se o deploy
    ainda nao propagou (ou o CDN ainda serve a versao antiga), o post
    sai com a imagem anterior — 5 nov 2026, 19:10: o post EN da tarde
    saiu com o template_3 antigo apesar de a preview nova (template_2,
    "UK COURT" em ciano) ja estar no repo."""
    mirror_match = re.search(r"/images/approved/([^/?#]+)$", str(public_url or ""))
    if not mirror_match:
        return None
    local_path = os.path.join("site", "images", "approved", mirror_match.group(1))
    if not os.path.isfile(local_path):
        return None
    try:
        with open(local_path, "rb") as f:
            local_hash = hashlib.md5(f.read()).hexdigest()
        resp = requests.get(public_url, timeout=timeout)
        if resp.status_code != 200:
            return False
        return hashlib.md5(resp.content).hexdigest() == local_hash
    except Exception:
        return False

ARQUIVO_AI_MAX_CANDIDATES = int(os.environ.get("ARQUIVO_AI_MAX_CANDIDATES", "600"))
ARQUIVO_REPLAY_HTML_MAX_BYTES = int(os.environ.get("ARQUIVO_REPLAY_HTML_MAX_BYTES", str(2 * 1024 * 1024)))
ARQUIVO_TEXTSEARCH_TIMEOUT = int(os.environ.get("ARQUIVO_TEXTSEARCH_TIMEOUT", "15"))
ARQUIVO_TEXTSEARCH_MAX_FAILURES_PER_YEAR = int(os.environ.get("ARQUIVO_TEXTSEARCH_MAX_FAILURES_PER_YEAR", "3"))
ARQUIVO_TEXTSEARCH_GLOBAL_FAILURE_LIMIT = int(os.environ.get("ARQUIVO_TEXTSEARCH_GLOBAL_FAILURE_LIMIT", "3"))
ARQUIVO_HOMEPAGE_TIMEOUT = int(os.environ.get("ARQUIVO_HOMEPAGE_TIMEOUT", "12"))
ARQUIVO_HOMEPAGE_MAX_FAILURES_PER_YEAR = int(os.environ.get("ARQUIVO_HOMEPAGE_MAX_FAILURES_PER_YEAR", "3"))
ARQUIVO_HOMEPAGE_GLOBAL_FAILURE_LIMIT = int(os.environ.get("ARQUIVO_HOMEPAGE_GLOBAL_FAILURE_LIMIT", "3"))
# Live discovery is deliberately independent from replay.  The latter may
# spend several minutes fetching already known capture pointers, while this
# fallback can otherwise make hundreds of serial textsearch/homepage calls
# before it ever reaches the stored captures.
try:
    ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS = float(
        os.environ.get("ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS", "300")
    )
except (TypeError, ValueError, OverflowError):
    ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS = 300.0
if not math.isfinite(ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS):
    ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS = 300.0
ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS = max(
    0.0, ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS
)
_ARQUIVO_LIVE_HOMEPAGE_CURSOR_PREFIX = "@homepage:"
ARQUIVO_CDXJ_DIR = os.environ.get("ARQUIVO_CDXJ_DIR", "arquivo_cdxj")
ARQUIVO_CAPTURE_HF_REPO = os.environ.get(
    "ARQUIVO_CAPTURE_HF_REPO", "MaNmAxImO/arquivo-pt-capture-index"
)
ARQUIVO_CAPTURE_HF_REVISION = os.environ.get("ARQUIVO_CAPTURE_HF_REVISION", "main")
ARQUIVO_CAPTURE_HINTS_REVISION = os.environ.get("ARQUIVO_CAPTURE_HINTS_REVISION", "main")
ARQUIVO_CAPTURE_HINTS_SEED = "6d59da177003536fcc489ee1f35d9e485aef9d92"
ARQUIVO_CAPTURE_HF_BATCH_ROWS = max(
    32, int(os.environ.get("ARQUIVO_CAPTURE_HF_BATCH_ROWS", "1000"))
)
ARQUIVO_CAPTURE_HF_CACHE = os.environ.get(
    "ARQUIVO_CAPTURE_HF_CACHE", str(Path.cwd() / ".cache" / "arquivo_capture_index")
)
ARQUIVO_NEWS_HF_REPO = os.environ.get(
    "ARQUIVO_NEWS_HF_REPO", "MaNmAxImO/arquivo-pt-news-index"
)
ARQUIVO_NEWS_HF_REVISION = os.environ.get("ARQUIVO_NEWS_HF_REVISION", "main")
ARQUIVO_NEWS_HF_BATCH_ROWS = max(
    32, int(os.environ.get("ARQUIVO_NEWS_HF_BATCH_ROWS", "128"))
)
ARQUIVO_NEWS_HF_CACHE = os.environ.get("ARQUIVO_NEWS_HF_CACHE", ARQUIVO_CAPTURE_HF_CACHE)
MAX_NVIDIA_CONTEXT_CHARS = int(os.environ.get("PUBLISHER_NVIDIA_MAX_CONTEXT_CHARS", "320"))
NVIDIA_DISABLED = False


def _arquivo_live_rotation_seed(target_date=None):
    """Use the edition date as a stable seed for supplemental search order."""
    if isinstance(target_date, datetime):
        target_date = target_date.date()
    elif not isinstance(target_date, date):
        try:
            target_date = date.fromisoformat(str(target_date)[:10])
        except (TypeError, ValueError):
            target_date = datetime.now().date()
    return target_date.toordinal()


def _rotate_arquivo_live_values(values, seed):
    values = list(values)
    if not values:
        return []
    offset = int(seed) % len(values)
    return values[offset:] + values[:offset]


def _arquivo_live_cursor_key(lang, month, day, years, terms, sources):
    payload = {
        "lang": str(lang),
        "month": int(month),
        "day": int(day),
        "years": [int(year) for year in years],
        "terms": [str(term) for term in terms],
        "sources": sorted(str(source) for source in sources),
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _read_arquivo_live_cursor(index, cursor_key):
    reader = getattr(index, "get_live_discovery_cursor", None)
    if not callable(reader):
        return None
    try:
        cursor = reader(cursor_key)
    except Exception as exc:
        print(f"[Arquivo.pt] Cursor de descoberta indisponível ({type(exc).__name__}); a iniciar rotação nova.")
        return None
    if not isinstance(cursor, (tuple, list)) or len(cursor) != 2:
        return None
    return str(cursor[0]), str(cursor[1])


def _save_arquivo_live_cursor(index, cursor_key, cursor):
    writer = getattr(index, "set_live_discovery_cursor", None)
    if not callable(writer) or not cursor:
        return
    try:
        writer(cursor_key, cursor[0], cursor[1])
    except Exception as exc:
        print(f"[Arquivo.pt] Cursor de descoberta não guardado ({type(exc).__name__}); a repetir este ponto.")


def _read_arquivo_replay_cursor(index, cursor_key):
    """Read the last replay boundary from the durable archive index."""
    if not index or not cursor_key:
        return None
    reader = getattr(index, "get_replay_cursor", None)
    if not callable(reader):
        return None
    try:
        value = reader(cursor_key)
    except Exception as exc:
        print(f"[Arquivo.pt] Cursor de replay indisponível ({type(exc).__name__}); a iniciar o ponto guardado.")
        return None
    value = str(value or "").strip()
    return value or None


def _save_arquivo_replay_cursor(index, cursor_key, candidate_key):
    """Checkpoint a replay boundary only after the index has persisted its batch."""
    if not index or not cursor_key or not candidate_key:
        return
    writer = getattr(index, "set_replay_cursor", None)
    if not callable(writer):
        return
    try:
        writer(cursor_key, candidate_key)
    except Exception as exc:
        # A failed checkpoint is safe but visible. The next run will replay the
        # already durable prefix and the existing index state will de-duplicate
        # it rather than losing a capture.
        print(f"[Arquivo.pt] Cursor de replay não guardado ({type(exc).__name__}); a repetir este ponto.")


def _arquivo_live_candidate_key(candidate):
    """Return a stable key for a raw live-discovery candidate."""
    try:
        return ArchiveNewsIndex.key_for(candidate["url"], candidate["timestamp"])
    except (KeyError, TypeError, ValueError):
        return hashlib.sha256(json.dumps(
            [candidate.get("url", ""), candidate.get("timestamp", "")],
            ensure_ascii=False,
        ).encode("utf-8")).hexdigest()


def _arquivo_live_candidate_table(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS live_discovery_candidates (
            cursor_key TEXT NOT NULL,
            candidate_key TEXT NOT NULL,
            payload TEXT NOT NULL,
            PRIMARY KEY (cursor_key, candidate_key)
        )
    """)


def _read_arquivo_live_candidates(index, cursor_key):
    """Load raw live candidates staged before their cursor was advanced."""
    connection = getattr(index, "_connection", None)
    if not callable(connection):
        return []
    try:
        with connection() as db:
            _arquivo_live_candidate_table(db)
            rows = db.execute(
                "SELECT payload FROM live_discovery_candidates WHERE cursor_key=?",
                (str(cursor_key),),
            ).fetchall()
        candidates = []
        for (raw,) in rows:
            try:
                candidate = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if isinstance(candidate, dict) and candidate.get("url") and candidate.get("timestamp"):
                candidates.append(candidate)
        return candidates
    except Exception as exc:
        print(f"[Arquivo.pt] Candidatos ao vivo não carregados ({type(exc).__name__}); a repetir a descoberta.")
        return []


def _save_arquivo_live_candidates(index, cursor_key, candidates):
    """Durably stage raw candidates before their live-search cursor advances."""
    if not candidates:
        return True
    connection = getattr(index, "_connection", None)
    if not callable(connection):
        # If a cursor writer exists, refusing to advance is safer than
        # checkpointing an in-memory candidate with no durable staging store.
        return not callable(getattr(index, "set_live_discovery_cursor", None))
    try:
        with connection() as db:
            _arquivo_live_candidate_table(db)
            db.executemany(
                """INSERT OR REPLACE INTO live_discovery_candidates
                   (cursor_key, candidate_key, payload) VALUES (?, ?, ?)""",
                [
                    (
                        str(cursor_key),
                        _arquivo_live_candidate_key(candidate),
                        json.dumps(candidate, ensure_ascii=False, separators=(",", ":")),
                    )
                    for candidate in candidates
                ],
            )
        return True
    except Exception as exc:
        print(f"[Arquivo.pt] Candidatos ao vivo não guardados ({type(exc).__name__}); o cursor fica neste ponto.")
        return False


def _drop_arquivo_live_candidates(index, cursor_key, candidate_keys):
    """Remove staged candidates only after replay state was committed."""
    keys = [str(key) for key in candidate_keys if key]
    if not keys:
        return
    connection = getattr(index, "_connection", None)
    if not callable(connection):
        return
    try:
        with connection() as db:
            _arquivo_live_candidate_table(db)
            db.executemany(
                "DELETE FROM live_discovery_candidates WHERE cursor_key=? AND candidate_key=?",
                [(str(cursor_key), key) for key in keys],
            )
    except Exception as exc:
        print(f"[Arquivo.pt] Candidatos ao vivo não removidos ({type(exc).__name__}); serão ignorados no próximo replay.")


def normalize_text(value, uppercase=False):
    if value is None:
        value = ""
    normalized = unicodedata.normalize("NFC", str(value)).strip()
    return normalized.upper() if uppercase else normalized


def compact_text(value, limit=MAX_NVIDIA_CONTEXT_CHARS):
    text = re.sub(r"\s+", " ", normalize_text(value)).strip()
    if len(text) <= limit:
        return text
    return text[: max(limit - 1, 0)].rstrip() + "..."


def fold_for_search(value):
    text = unicodedata.normalize("NFKD", normalize_text(value))
    return "".join(ch for ch in text if not unicodedata.combining(ch)).lower()


def score_arquivo_candidate(item):
    # A URL alone cannot establish editorial relevance. Keep the pointer
    # eligible for replay without awarding it a content score.
    if not normalize_text(item.get("title")) and not normalize_text(item.get("snippet")):
        return 0
    # A pré-seleção precisa de títulos e contexto curto; alguns snippets podem
    # conter o artigo inteiro. O artigo completo continua disponível para a
    # validação posterior dos candidatos que avançam no processo.
    snippet = str(item.get("snippet", ""))[:600]
    text = fold_for_search(
        " ".join(
            [
                item.get("title", ""),
                snippet,
                str(item.get("url", ""))[:500],
                item.get("domain", ""),
            ]
        )
    )
    domain = normalize_text(item.get("domain", "")).lower()
    score = 0

    news_domains = {
        "publico.pt", "dn.pt", "jn.pt", "observador.pt", "sicnoticias.pt",
        "rtp.pt", "expresso.pt", "noticiasaominuto.com", "abola.pt",
        "record.pt", "ojogo.pt",
    }
    magazine_domains = {
        "caras.pt", "flash.pt", "tv7dias.pt", "holofote.pt", "selfie.iol.pt",
        "lux.iol.pt", "nit.pt", "timeout.pt", "blitz.pt", "mag.sapo.pt",
        "activa.pt", "maxima.pt", "exameinformatica.pt",
    }
    weak_terms = [
        "agenda", "programacao", "horoscopo", "meteorologia", "farmacias",
        "transito", "obituario", "classificados", "opiniao", "artigo de opiniao",
        "cronica", "saldos", "promocao", "promoção", "desconto", "descontos",
        "liquidacao", "liquidação", "loja", "lojas", "compras", "shopping",
        "outlet", "catalogo", "catálogo", "festival", "concerto", "cinema",
        "filme", "serie", "album", "cancao", "oscar", "globo de ouro",
        "famosos", "celebridades", "locais habituais", "nas bancas", "debate",
        "duelo", "entrevista", "comentario", "sondagem", "intencao de voto",
        "convencao", "secretariado", "sair das listas", "apura-se", "apurado",
        "meias-finais", "quartos-de-final", "oitavos-de-final", "terceiro lugar",
        "fase de grupos", "gemeos", "filhos", "gravida", "casamento", "ferias",
        "podcast", "video-opiniao", "galeria", "fotos da semana",
        # Rotina administrativa, burocracia menor e notas processuais recorrentes
        "renova estado de emergencia", "renovacao do estado de emergencia",
        "tabela taxas", "taxas de entrega", "mefedrona", "adia extincao",
        "adia por seis meses", "evita encerramento do governo", "orcamento parcial",
        "orcamento provisorio", "revogacao de decretos", "edificios mais eficientes",
        "alimentacao saudavel nas escolas", "derrame de petroleo", "inspecao do sef",
    ]

    if domain in news_domains:
        score += 4
    elif domain in magazine_domains:
        score -= 6

    for term in weak_terms:
        if term in text:
            score -= 6

    title_clean = normalize_text(item.get("title", ""))
    words = title_clean.split()
    if 5 <= len(words) <= 18:
        score += 2
    if re.search(r"\b[A-Z][\w-]+(?:\s+[A-Z][\w-]+){1,3}\b", title_clean):
        score += 2
    if "/tag/" in text or "/autor/" in text or "/opiniao/" in text:
        score -= 8

    # Prioritize major domestic/national news sections over routine sub-feeds
    if any(p in text for p in ["/pais/", "/nacional/", "/sociedade/", "/politica/"]):
        score += 6
    elif any(p in text for p in ["/economia/", "/mundo/"]):
        score += 3
    if "/lusa/" in text or "/comunicados/" in text or "/fugas." in text or "/cinecartaz." in text:
        score -= 8
    if any(p in text for p in ["estudo conclui", "cientistas estudam", "investigadores de", "laboratorio pioneiro"]):
        score -= 6
    if any(p in text for p in ["esqueleto", "ossadas", "tumulo", "túmulo", "fossil", "fóssil", "arqueolog", "milenares", "adega"]):
        score -= 10
    if any(p in text for p in ["venezuela", "maduro", "peru", "bolivia", "guatemala", "nicaragua"]):
        score -= 4

    # Structural impact keywords: executive decisions, emergencies, collective measures, major trials
    structural_terms = [
        "governo", "estado", "supremo", "tribunal", "parlamento", "lei", "decreto", "decreta",
        "aprova", "encerra", "encerramento", "fecha", "fecho", "suspende", "suspensao",
        "escola", "escolas", "aulas", "ensino", "universidade", "universidades",
        "alerta", "emergencia", "emergência", "quarentena", "confinamento", "saude publica", "saúde pública",
        "hospitais", "pandemia", "condena", "prisao", "prisão", "fraude",
        "acordo", "tratado", "soberania", "fronteira", "fronteiras", "europa", "uniao europeia"
    ]
    for st in structural_terms:
        if st in text:
            score += 4
    return score


def select_arquivo_candidate_pool(candidate_articles, max_total=ARQUIVO_AI_MAX_CANDIDATES):
    indexed = list(enumerate(candidate_articles))
    if max_total <= 0:
        max_total = len(indexed)

    # Group by year first so every available archive period can be represented.
    by_year = {}
    for pair in indexed:
        _idx, item = pair
        year = str(item.get("year") or item.get("timestamp") or "")[:4] or "0000"
        by_year.setdefault(year, []).append(pair)

    for year, items in by_year.items():
        items.sort(
            key=lambda pair: (
                bool(pair[1].get("verified_pointer")),
                bool(pair[1].get("publication_hint")),
                score_arquivo_candidate(pair[1]),
                str(pair[1].get("title", "")),
            ),
            reverse=True,
        )

    selected = []
    selected_indexes = set()

    def add(pair):
        idx, _item = pair
        if idx in selected_indexes or len(selected) >= max_total:
            return
        selected.append(pair)
        selected_indexes.add(idx)

    # Round-robin across all available years (oldest and newest interleaved)
    sorted_years = sorted(by_year.keys())
    max_rounds = max((len(v) for v in by_year.values()), default=0)
    for r in range(max_rounds):
        if len(selected) >= max_total:
            break
        for y in sorted_years:
            if r < len(by_year[y]):
                add(by_year[y][r])

    return selected


def select_arquivo_fallback_indexes(candidate_articles, max_total=5):
    return [idx for idx, _item in select_arquivo_candidate_pool(candidate_articles, max_total=max_total)]


STATIC_URL_EXTENSIONS = (
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".css", ".js",
    ".woff", ".woff2", ".ttf", ".otf", ".mp4", ".mp3", ".avi", ".mov", ".pdf",
    ".zip", ".rar", ".xml", ".json", ".rss",
)


def arquivo_cdxj_paths_for_day(year, month, day):
    root = Path(ARQUIVO_CDXJ_DIR)
    if not root.exists():
        return []

    date_compact = f"{year}{month:02d}{day:02d}"
    date_dash = f"{year}-{month:02d}-{day:02d}"
    month_day = f"{month:02d}-{day:02d}"
    suffixes = ("cdxj", "cdxj.gz", "jsonl", "jsonl.gz", "ndjson", "ndjson.gz")
    bases = [
        root / date_compact,
        root / date_dash,
        root / str(year) / date_compact,
        root / str(year) / date_dash,
        root / str(year) / month_day,
        root / str(year) / f"{month:02d}" / f"{day:02d}",
        root / month_day / str(year),
        root / str(year),
    ]

    paths = []
    for base in bases:
        for suffix in suffixes:
            path = Path(f"{base}.{suffix}")
            if path.exists() and path not in paths:
                paths.append(path)
    return paths


def iter_cdxj_records(path):
    opener = gzip.open if str(path).lower().endswith(".gz") else open
    try:
        with opener(path, "rt", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if not line or line[0] == "#":
                    continue
                # Validate the URL and MIME fields after decoding. A string
                # in a headline or query parameter must not drop a capture.
                line = line.strip()
                timestamp = ""
                payload = None
                if line.startswith("{"):
                    payload = line
                else:
                    parts = line.split(maxsplit=2)
                    if len(parts) >= 3:
                        timestamp = parts[1]
                        payload = parts[2]
                if not payload:
                    continue
                try:
                    record = json.loads(payload)
                except Exception:
                    continue
                if timestamp and not record.get("timestamp") and not record.get("tstamp"):
                    record["_cdxj_timestamp"] = timestamp
                yield record
    except Exception as exc:
        print(f"[Arquivo.pt][CDXJ] Erro ao ler {path}: {exc}")


def clean_headline_text(title):
    """Sanitiza títulos e manchetes removendo resíduos técnicos de URLs,
    hashes hexadecimais, IDs numéricos de CMS, extensões de ficheiro e palavras truncadas.
    """
    if not title:
        return ""
    text = html.unescape(normalize_text(title)).strip()
    # Remove prefixo de ano como "[2010] "
    text = re.sub(r"^\[\d{3,4}\]\s*", "", text).strip()

    # Remove extensões de URL (.html, .htm, .aspx, .asp, .php)
    text = re.sub(r"\.(?:html?|aspx?|php)$", "", text, flags=re.IGNORECASE).strip()

    # Remove iterativamente sufixos de IDs alfanuméricos, códigos hexadecimais ou marcadores de artigo
    prev = None
    while prev != text:
        prev = text
        # Hashes hexadecimais (7 a 12 caracteres hex), IDs com prefixo b/v ou numéricos longos (ex: 83f5ea93, b2178910, 1673000)
        text = re.sub(r"[\s\-_]+(?:[a-f0-9]{7,12}|b\d{6,10}|v?\d{5,12})$", "", text, flags=re.IGNORECASE).strip()
        # Sufixos de CMS (ex: noticia-12345, artigo-12345, foto, galeria)
        text = re.sub(r"[\s\-_]+(?:noticia|artigo|foto|video|galeria)[\s\-_]*\d*$", "", text, flags=re.IGNORECASE).strip()
        # Dígitos soltos ou letras isoladas no final (exceto preposições/artigos válidos)
        text = re.sub(r"[\s\-_]+(?!(?:e|a|o|à)\b)[a-z0-9]$", "", text, flags=re.IGNORECASE).strip()

    # Correção de palavras truncadas por limites de comprimento de slug em jornais
    TRUNCATED_WORD_REPLACEMENTS = {
        "hosp": "hospitais",
        "gover": "governo",
        "minist": "ministério",
        "admin": "administração",
        "tribun": "tribunal",
        "nacion": "nacional",
        "repub": "república",
        "presid": "presidente",
        "educ": "educação",
        "inter": "internacional",
    }
    words = text.split()
    if words:
        last_low = words[-1].lower().rstrip(" ,;:-.")
        if last_low in TRUNCATED_WORD_REPLACEMENTS:
            words[-1] = TRUNCATED_WORD_REPLACEMENTS[last_low]
            text = " ".join(words)
        elif len(last_low) <= 4 and last_low not in {
            "ano", "anos", "dia", "dias", "mes", "mês", "lei", "leis", "paz", "fim", "sul", "mar",
            "psd", "cds", "pcp", "cdu", "stj", "tcl", "paf", "fmi", "bce", "ue", "onu", "eua", "otan",
            "psp", "gnr", "pj", "sef", "irs", "irc", "iva", "dap", "tap", "cgd", "bcp", "bpi", "bes",
            "diz", "quer", "pede", "tera", "terá", "teve", "vai", "vem", "ha", "há", "ja", "já", "so", "só",
            "sem", "sob", "com", "por", "que", "uma", "uns", "nem", "mas", "bem", "bom", "mau", "mal",
            "alto", "baixa", "novo", "nova", "lusa", "rtp", "sic", "tvi", "lixo", "ouro", "taxa", "jogo",
            "caso", "voto", "pais", "país", "vida", "modo", "fogo", "sede", "zona", "rede", "base", "meta",
            "mais", "stop", "euro", "pena", "mil", "pelo", "pela"
        }:
            # Only strip a single trailing character as slug noise. Short
            # terms can be real formulas or acronyms (for example, chemical
            # notation), so length alone is not evidence of truncation.
            if len(last_low) == 1 and not words[-1].rstrip(" ,;:-.").isupper():
                words.pop()
                text = " ".join(words)

    # Limpeza de pontuação dangling e aspas desemparelhadas
    text = re.sub(r"\s+", " ", text).strip(" -:;,.!?'\"")
    if text.count('"') % 2 == 1:
        text = text.replace('"', "")
    if text.count("'") % 2 == 1:
        text = text.replace("'", "")

    if text:
        text = text[:1].upper() + text[1:]
    return text


def title_from_url(url):
    parsed = urlparse(url)
    path = unquote(parsed.path or "").strip("/")
    segments = [seg for seg in path.split("/") if seg and not seg.isdigit()]
    slug = segments[-1] if segments else ""
    slug = re.sub(r"\.[a-z0-9]{2,6}$", "", slug, flags=re.IGNORECASE)
    slug = re.sub(r"^(?:19|20)\d{2}[-_/]\d{1,2}[-_/]\d{1,2}[-_/]*", "", slug)

    prev_slug = None
    while prev_slug != slug:
        prev_slug = slug
        slug = re.sub(r"[-_/]+(?:[a-f0-9]{7,12}|b\d{6,10}|v?\d{5,}|\d{1,2})$", "", slug, flags=re.IGNORECASE)
        slug = re.sub(r"[-_/]+(?:noticia|artigo|foto|video|galeria)[-_/]*\d*$", "", slug, flags=re.IGNORECASE)

    slug = re.sub(r"[-_]+", " ", slug)
    slug = re.sub(r"\s+", " ", slug).strip(" -_/")
    slug = clean_headline_text(slug)
    alpha_words = [w for w in slug.split() if re.search(r"[a-zA-ZÀ-ÿ]{3,}", w)]
    if not slug or len(slug) < 14 or len(alpha_words) < 3:
        return ""
    return slug[:1].upper() + slug[1:]


def source_domain_for_url(url, sources):
    try:
        return _article_domain(url, sources)
    except ValueError:
        return ""


def is_probable_article_url(url):
    path = urlparse(url).path.lower()
    if not path or path == "/":
        return False
    if any(path.endswith(ext) for ext in STATIC_URL_EXTENSIONS):
        return False
    exclude = [
        "/opiniao/", "/editorial/", "/tag/", "/tags/", "/autor/", "/author/",
        "/comentarios/", "/page/", "/feed/", "/wp-json/", "/wp-admin/",
        "/comments/", "/blogs/", "/opinion/", "/pesquisa", "/search",
        "/login", "/logout", "/newsletter", "/passatempos/",
        "/publicidade/", "/comercial/", "/servico/infouteis/",
    ]
    if any(x in path for x in exclude):
        return False
    include = [
        "/noticia", "/noticias/", "/article/", "/politica/", "/economia/",
        "/desporto/", "/sociedade/", "/cultura/", "/local/", "/insolito/",
        "/gente/", "/bizarro/", "/curioso/", "/famosos/", "/vida/",
        "/champions/", "/mundial/", "/euro/", "/espetaculo/",
        "/entertainment/", "/showbiz/", "/sport/", "/lifestyle/", "/odd/",
        "/weird/", "/bizarre/", "/pais/", "/mundo/", "/musica/", "/cinema/",
        "/televisao/", "/tecnologia/",
    ]
    return (
        path.endswith(".html")
        or ".asp" in path
        or "/jornal/noticia/" in path
        or "/shownews.asp" in path
        or re.search(r"/20\d{2}/\d{1,2}/\d{1,2}/", path)
        or any(x in path for x in include)
    )


def _article_domain(url, sources):
    host = (urlparse(url).hostname or "").rstrip(".")
    return next((src["domain"] for src in sources
                 if host == src["domain"] or host.endswith("." + src["domain"])
                 or host in NEWS_DOMAIN_HOST_ALIASES.get(src["domain"], ())), "")


def _capture_candidate_dedupe_key(candidate):
    """Return the stable identity used to deduplicate one capture pointer."""
    digest = candidate.get("digest") or ""
    if digest:
        return "digest", str(digest)
    return "url", str(candidate.get("url") or ""), str(candidate.get("timestamp") or "")


def _verified_article_url_keys(articles, month, day):
    """Return canonical URLs already backed by publication-date evidence."""
    wanted = f"{int(month):02d}-{int(day):02d}"
    verified = set()
    for article in articles:
        published = verified_index_date(
            article.get("source_published_at"),
            article.get("source_date_evidence") or article.get("date_evidence"),
            article.get("archive_capture_at"),
        )
        if not published or published[5:10] != wanted:
            continue
        url = article.get("canonical_url") or article.get("url") or article.get("source_url")
        canonical = canonical_article_url(url)
        if canonical:
            verified.add(canonical)
    return verified


def _capture_candidate(record, sources, seen_urls, month, day, capture_year=None, *, indexed=False):
    stamp = str(record.get("timestamp") or record.get("tstamp") or record.get("_cdxj_timestamp") or "")
    stamp = re.sub(r"\D", "", stamp)[:14]
    if len(stamp) == 8:
        stamp += "120000"
    if len(stamp) != 14 or (capture_year and not stamp.startswith(f"{capture_year}{month:02d}{day:02d}")):
        return None
    status = str(record.get("status") or record.get("statuscode") or record.get("statusCode") or "")
    mime = str(record.get("mime") or record.get("mimeType") or record.get("mimetype") or "").lower()
    if status not in {"", "200", "-"} or (mime and "html" not in mime and "text/plain" not in mime):
        return None
    url = str(record.get("url") or record.get("originalURL") or record.get("original") or record.get("url_original") or "").strip()
    if not url.startswith(("http://", "https://")):
        return None
    try:
        # A missing source filter keeps every archived domain eligible. The
        # original page still has to pass article and publication-date checks.
        domain = urlparse(url).hostname if sources is None else _article_domain(url, sources)
        if not domain or urlparse(url).username is not None:
            return None
        uncertain_path = not indexed and not is_probable_article_url(url)
        hint = date_hint(url)
        # A capture URL is a pointer, never evidence of a published headline.
        # Missing titles are recovered from the archived page before editorial scoring.
        title = normalize_text(record.get("title") or (record.get("metadata") or {}).get("title"))
    except (ValueError, AttributeError):
        return None
    if (not capture_year and hint[5:] != f"{month:02d}-{day:02d}"
            and record.get("route_day") != f"{month:02d}-{day:02d}"):
        return None
    year = int((hint or stamp)[:4])
    # Preserve alternative snapshots for retries; identical captures have the
    # same content digest. An empty title can still be resolved from HTML.
    digest = record.get("digest") or ""
    if digest == "-":
        digest = ""
    # A CDXJ digest identifies identical archived bytes even when the same
    # page was captured under multiple canonical URLs. Deduplicate those
    # candidates within this run while retaining every capture in the index.
    key = _capture_candidate_dedupe_key({"digest": digest, "url": url, "timestamp": stamp})
    if seen_urls is not None:
        if key in seen_urls:
            return None
        seen_urls.add(key)
    return dict(url=url, title=title, snippet=normalize_text(record.get("snippet") or record.get("text") or title),
                timestamp=stamp, domain=domain, year=year, digest=digest, uncertain_path=uncertain_path,
                verified_pointer=indexed,
                publication_hint=hint if hint[5:] == f"{month:02d}-{day:02d}" else record.get("route_day", ""))


def load_arquivo_cdxj_candidates_for_day(year, month, day, sources, seen_urls):
    candidates = []
    for path in arquivo_cdxj_paths_for_day(year, month, day):
        for record in iter_cdxj_records(path):
            item = _capture_candidate(record, sources, seen_urls, month, day, year)
            if item:
                candidates.append(item)
    return candidates


def _mark_archive_metadata_error(state, reason):
    """Keep remote-index failures visible to the caller that owns scan completion."""
    if not isinstance(state, dict):
        return
    errors = state.setdefault("metadata_errors", [])
    if reason not in errors:
        errors.append(reason)


def _capture_manifest_identity(payload, raw_bytes, revision):
    """Return a stable cache identity for the public capture-index manifest.

    The manifest is served from a mutable HF branch in normal operation.  The
    branch name alone therefore cannot identify the set of shards that a
    restored local cache belongs to.  Prefer the exporter-provided digest and
    fall back to the exact downloaded bytes for older manifests.
    """
    declared = str((payload or {}).get("manifest_sha256") or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{64}", declared):
        canonical = dict(payload)
        canonical.pop("manifest_sha256", None)
        expected = hashlib.sha256(json.dumps(
            canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")).hexdigest()
        if declared != expected:
            return ""
        digest = declared
    else:
        # Older complete manifests have no self-declared digest.  Their exact
        # bytes still make a safe identity for cache invalidation.
        digest = hashlib.sha256(raw_bytes).hexdigest()
    return f"{revision}:{digest}"


def _capture_cache_dir(cache_identity=""):
    """Use a manifest-specific directory for remote capture shards."""
    digest = str(cache_identity or "").rsplit(":", 1)[-1].strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        return ARQUIVO_CAPTURE_HF_CACHE
    return str(Path(ARQUIVO_CAPTURE_HF_CACHE) / f"manifest-{digest}")


def _validate_hf_capture_manifest(repo_id, paths, revision, *, failure_state=None, downloads=None):
    """Validate the public capture index before returning any shard paths.

    Custom repositories used for local development may predate the manifest;
    they retain the legacy behavior.  The production capture-index repository
    is required to publish one, and an absent or partial manifest is a hard
    metadata error so the caller cannot certify a complete archive scan.
    """
    is_public_capture_repo = repo_id == "MaNmAxImO/arquivo-pt-capture-index"
    manifest_name = "index_manifest.json"
    if manifest_name not in paths:
        if is_public_capture_repo:
            _mark_archive_metadata_error(failure_state, "capture_index_manifest_missing")
            return False
        return True
    try:
        raw_path = _hf_metadata_download(
            repo_id, manifest_name, revision, ARQUIVO_CAPTURE_HF_CACHE, downloads
        )
        raw_bytes = Path(raw_path).read_bytes()
        payload = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        print(f"[Arquivo.pt][HF] Manifesto do índice inválido ({type(exc).__name__}).")
        _mark_archive_metadata_error(failure_state, "capture_index_manifest_invalid")
        return False
    if not isinstance(payload, dict):
        _mark_archive_metadata_error(failure_state, "capture_index_manifest_invalid")
        return False
    identity = _capture_manifest_identity(payload, raw_bytes, revision)
    if not identity:
        _mark_archive_metadata_error(failure_state, "capture_index_manifest_checksum_invalid")
        return False
    if isinstance(failure_state, dict):
        failure_state["capture_index_manifest_revision"] = revision
        failure_state["capture_index_manifest_sha256"] = identity.split(":", 1)[1]
        failure_state["capture_index_cache_identity"] = identity
        failure_state["capture_index_manifest_complete"] = payload.get("complete") is True
    if isinstance(downloads, dict):
        # A private marker avoids changing the public download API while
        # making every shard fetched in this run use the validated snapshot.
        downloads["__capture_index_cache_identity__"] = identity
    if payload.get("complete") is not True:
        _mark_archive_metadata_error(failure_state, "capture_index_incomplete")
        print("[Arquivo.pt][HF] O manifesto do índice declara cobertura incompleta; "
              "a pesquisa ficará pendente.", flush=True)
        return False
    return True


def _hf_capture_files_for_day(repo_id, month, day, years, revision, *, failure_state=None,
                              downloads=None):
    """List only the public capture-index shards needed for one calendar day."""
    try:
        from huggingface_hub import HfApi
    except ImportError:
        _mark_archive_metadata_error(failure_state, "capture_index_dependency_missing")
        return []
    api = HfApi(token=os.environ.get("HF_TOKEN") or None)
    prefix = f"captures/source_day={month:02d}-{int(day):02d}/"
    try:
        # List the repository once. A day can be absent for some years, and
        # that is a normal empty partition rather than a remote-source error.
        all_paths = api.list_repo_files(
            repo_id=repo_id,
            revision=revision,
            repo_type="dataset",
        )
        paths = sorted({
            path for path in all_paths
            if path.endswith(".parquet") and path.startswith(prefix)
        })
        if not _validate_hf_capture_manifest(
                repo_id, all_paths, revision, failure_state=failure_state, downloads=downloads):
            return []
        return paths
    except Exception as exc:
        # A missing repository, authentication failure, or network error is
        # handled by the existing local CDXJ and Arquivo.pt fallbacks.
        print(f"[Arquivo.pt][HF] Índice remoto indisponível ({type(exc).__name__}); a usar fontes locais.")
        _mark_archive_metadata_error(failure_state, "capture_index_listing_failed")
        return []


def _hf_metadata_download(repo_id, filename, revision, cache_dir, downloads=None):
    """Reuse a downloaded shard across the metadata scan and its lazy replay."""
    from huggingface_hub import hf_hub_download

    cache_identity = downloads.get("__capture_index_cache_identity__", "") if downloads else ""
    effective_cache_dir = _capture_cache_dir(cache_identity) if repo_id == ARQUIVO_CAPTURE_HF_REPO else cache_dir
    key = (repo_id, filename, revision, effective_cache_dir)
    if downloads is not None and key in downloads:
        return downloads[key]
    path = str(hf_hub_download(
        repo_id=repo_id, filename=filename, repo_type="dataset",
        revision=revision, cache_dir=effective_cache_dir,
    ))
    if downloads is not None:
        downloads[key] = path
    return path


def iter_hf_publication_hints_for_day(month, day, *, downloads=None, failure_state=None):
    """Read cross-day URL hints. The fetched page must still prove its date."""
    if not ARQUIVO_CAPTURE_HF_REPO:
        return
    try:
        import duckdb
        from huggingface_hub import HfApi
    except ImportError:
        _mark_archive_metadata_error(failure_state, "publication_hints_dependency_missing")
        return
    route_day = f"{month:02d}-{day:02d}"
    prefix = f"publication_hints/route_day={route_day}/"
    try:
        revisions = []
        # The bootstrap may contain older hints absent from the current revision.
        if (ARQUIVO_CAPTURE_HINTS_REVISION == "main"
                and ARQUIVO_CAPTURE_HF_REPO == "MaNmAxImO/arquivo-pt-capture-index"):
            revisions.append((ARQUIVO_CAPTURE_HINTS_SEED, [prefix + "data.parquet"]))
        try:
            api = HfApi(token=os.environ.get("HF_TOKEN") or None)
            paths = [path for path in api.list_repo_files(
                repo_id=ARQUIVO_CAPTURE_HF_REPO, revision=ARQUIVO_CAPTURE_HINTS_REVISION,
                repo_type="dataset",
            ) if path.startswith(prefix) and path.endswith(".parquet")]
            revisions.append((ARQUIVO_CAPTURE_HINTS_REVISION, sorted(paths)))
        except Exception as exc:
            print(f"[Arquivo.pt][HF] Atualizações das pistas indisponíveis ({type(exc).__name__}).")
            _mark_archive_metadata_error(failure_state, "publication_hints_listing_failed")
        local = []
        for revision, paths in revisions:
            for path in paths:
                try:
                    local.append(_hf_metadata_download(
                        ARQUIVO_CAPTURE_HF_REPO, path, revision, ARQUIVO_CAPTURE_HF_CACHE, downloads
                    ))
                except Exception as exc:
                    print(f"[Arquivo.pt][HF] Pista indisponível ({type(exc).__name__}).")
                    _mark_archive_metadata_error(failure_state, "publication_hints_download_failed")
        if not local:
            return
        with duckdb.connect(":memory:") as db:
            db.execute("SET memory_limit='128MB'")
            db.execute("SET threads=1")
            cursor = db.execute("""
                SELECT url, captured_at, digest, mime, source_file
                FROM read_parquet(?, union_by_name=true)
                ORDER BY substr(captured_at, 1, 4) DESC, source_file, byte_offset
            """, [local])
            columns = [item[0] for item in cursor.description]
            while rows := cursor.fetchmany(ARQUIVO_CAPTURE_HF_BATCH_ROWS):
                for values in rows:
                    yield dict(zip(columns, values), route_day=route_day)
    except Exception as exc:
        print(f"[Arquivo.pt][HF] Pistas de outros dias indisponíveis ({type(exc).__name__}).")
        _mark_archive_metadata_error(failure_state, "publication_hints_read_failed")


def iter_hf_capture_records_for_day(month, day, years, paths=None, *, downloads=None, failure_state=None):
    """Yield all capture rows for ``MM-DD`` in bounded Parquet batches.

    The dataset retains every capture. This reader only selects one replay
    pointer per non-empty digest (and per exact URL/timestamp when no digest
    exists) for the requested capture day; it never applies an editorial cap.
    """
    if not ARQUIVO_CAPTURE_HF_REPO or not years:
        return
    try:
        import duckdb
        import huggingface_hub
    except ImportError:
        _mark_archive_metadata_error(failure_state, "capture_records_dependency_missing")
        return
    if paths is None:
        paths = _hf_capture_files_for_day(
            ARQUIVO_CAPTURE_HF_REPO, month, day, years, ARQUIVO_CAPTURE_HF_REVISION,
            failure_state=failure_state,
        )
    if not paths:
        return
    local_paths = []
    for path in paths:
        try:
            local_paths.append(_hf_metadata_download(
                ARQUIVO_CAPTURE_HF_REPO, path, ARQUIVO_CAPTURE_HF_REVISION,
                ARQUIVO_CAPTURE_HF_CACHE, downloads,
            ))
        except Exception as exc:
            print(f"[Arquivo.pt][HF] Falha ao obter {path}: {type(exc).__name__}; a continuar.")
            _mark_archive_metadata_error(failure_state, "capture_records_download_failed")
    if not local_paths:
        return
    quoted = ", ".join("'" + path.replace("'", "''") + "'" for path in local_paths)
    year_values = ", ".join(f"'{int(year):04d}'" for year in sorted(set(years)))
    sql = f"""
        WITH captures AS (
            SELECT source_file, byte_offset, captured_at, url, digest, mime,
                   source_year, source_day
            FROM read_parquet([{quoted}], hive_partitioning=true)
            WHERE source_day = '{int(month):02d}-{int(day):02d}'
              AND source_year IN ({year_values})
        ), ranked AS (
            SELECT *, row_number() OVER (
                PARTITION BY digest
                ORDER BY source_year, source_file, byte_offset
            ) AS digest_rank
            FROM captures
            WHERE digest IS NOT NULL AND digest <> '' AND digest <> '-'
        ), empty_digest AS (
            SELECT *, row_number() OVER (
                PARTITION BY url, captured_at
                ORDER BY source_year, source_file, byte_offset
            ) AS url_rank
            FROM captures
            WHERE digest IS NULL OR digest = '' OR digest = '-'
        ), unique_captures AS (
            SELECT source_file, byte_offset, captured_at, url, digest, mime, source_year, source_day
            FROM ranked WHERE digest_rank = 1
            UNION ALL
            SELECT source_file, byte_offset, captured_at, url, digest, mime, source_year, source_day
            FROM empty_digest WHERE url_rank = 1
        ), hinted AS (
            SELECT *, CASE
                WHEN regexp_matches(lower(url), '/(19|20)[0-9]{{2}}[-_/]{int(month):02d}[-_/]{int(day):02d}([^0-9]|$)')
                    THEN 0
                WHEN regexp_matches(lower(url), '/(noticia|noticias|article|politica|economia|sociedade|cultura|desporto)/|[.]html($|[?#])')
                    THEN 1
                ELSE 2 END AS priority
            FROM unique_captures
        ), interleaved AS (
            SELECT *, row_number() OVER (
                PARTITION BY priority, source_year
                ORDER BY source_file, byte_offset
            ) AS position_in_year
            FROM hinted
        )
        SELECT source_file, byte_offset, captured_at, url, digest, mime, source_year, source_day
        FROM interleaved
        ORDER BY priority, position_in_year, source_year DESC
    """
    try:
        with duckdb.connect(":memory:") as db:
            db.execute("SET memory_limit='128MB'")
            db.execute("SET threads=1")
            cursor = db.execute(sql)
            columns = [item[0] for item in cursor.description]
            while rows := cursor.fetchmany(ARQUIVO_CAPTURE_HF_BATCH_ROWS):
                for values in rows:
                    yield dict(zip(columns, values))
    except Exception as exc:
        print(f"[Arquivo.pt][HF] Falha ao ler as partições remotas ({type(exc).__name__}); a usar fontes locais.")
        _mark_archive_metadata_error(failure_state, "capture_records_read_failed")


def _hf_news_files_for_day(repo_id, month, day, years, revision, *, failure_state=None):
    """List verified-news Parquet partitions for one target calendar day."""
    try:
        from huggingface_hub import HfApi
    except ImportError:
        _mark_archive_metadata_error(failure_state, "verified_news_dependency_missing")
        return []
    wanted = {
        f"articles/calendar_day={int(month):02d}-{int(day):02d}/year={int(year):04d}.parquet"
        for year in years
    }
    try:
        paths = HfApi(token=os.environ.get("HF_TOKEN") or None).list_repo_files(
            repo_id=repo_id, revision=revision, repo_type="dataset"
        )
        return sorted(path for path in paths if path in wanted)
    except Exception as exc:
        print(f"[Arquivo.pt][HF] Índice factual remoto indisponível ({type(exc).__name__}); a usar cache local.")
        _mark_archive_metadata_error(failure_state, "verified_news_listing_failed")
        return []


def _remote_news_payload(row):
    """Convert one public fact row to the payload returned by for_day()."""
    payload = row.get("payload")
    if payload:
        try:
            if isinstance(payload, (bytes, bytearray)):
                payload = payload.decode("utf-8")
            if isinstance(payload, str):
                payload = json.loads(payload)
            if isinstance(payload, dict):
                payload = dict(payload)
            else:
                payload = None
        except (TypeError, ValueError, UnicodeError):
            payload = None
    if payload is None:
        def decode(value, fallback):
            if value is None or value == "":
                return fallback
            if isinstance(value, (bytes, bytearray)):
                value = value.decode("utf-8", "replace")
            if isinstance(value, str):
                try:
                    return json.loads(value)
                except (TypeError, ValueError):
                    return fallback
            return value

        payload = {
            "url": row.get("url") or row.get("canonical_url") or "",
            "source_url": row.get("source_url") or "",
            "archive_capture_at": row.get("archive_capture_at") or "",
            "source_published_at": row.get("source_published_at") or "",
            "source_date_evidence": row.get("date_evidence") or "",
            "canonical_url": row.get("canonical_url") or "",
            "title": row.get("title") or "",
            "summary": row.get("summary") or "",
            "ai_summary": row.get("summary") or "",
            "global_context": row.get("global_context") or row.get("summary") or "",
            "source_profile": row.get("source_profile") or "",
            "content_mode": row.get("content_mode") or "news_story",
            "duplicate_key": row.get("duplicate_key") or "",
            "topic_terms": decode(row.get("topic_terms"), []),
            "people_candidates": decode(row.get("people_candidates"), []),
            "institution_candidates": decode(row.get("institution_candidates"), []),
        }
    for key, value in {
        "url": row.get("url") or row.get("canonical_url"),
        "source_url": row.get("source_url"),
        "archive_capture_at": row.get("archive_capture_at"),
        "source_published_at": row.get("source_published_at"),
        "source_date_evidence": row.get("date_evidence") or row.get("source_date_evidence"),
        "source_access_method": row.get("source_access_method"),
        "canonical_url": row.get("canonical_url"),
    }.items():
        if not payload.get(key) and value:
            payload[key] = value
    return payload


def iter_hf_verified_news_for_day(month, day, years, *, failure_state=None):
    """Yield all verified public facts for a target day in bounded batches."""
    if not ARQUIVO_NEWS_HF_REPO or not years:
        return
    try:
        import duckdb
        from huggingface_hub import hf_hub_download
    except ImportError:
        _mark_archive_metadata_error(failure_state, "verified_news_dependency_missing")
        return
    paths = _hf_news_files_for_day(
        ARQUIVO_NEWS_HF_REPO, month, day, years, ARQUIVO_NEWS_HF_REVISION,
        failure_state=failure_state,
    )
    if not paths:
        return
    local_paths = []
    for path in paths:
        try:
            local_paths.append(str(hf_hub_download(
                repo_id=ARQUIVO_NEWS_HF_REPO,
                filename=path,
                repo_type="dataset",
                revision=ARQUIVO_NEWS_HF_REVISION,
                cache_dir=ARQUIVO_NEWS_HF_CACHE,
            )))
        except Exception as exc:
            print(f"[Arquivo.pt][HF] Falha ao obter factos {path}: {type(exc).__name__}; a continuar.")
            _mark_archive_metadata_error(failure_state, "verified_news_download_failed")
    if not local_paths:
        return
    quoted = ", ".join("'" + path.replace("'", "''") + "'" for path in local_paths)
    try:
        with duckdb.connect(":memory:") as db:
            db.execute("SET memory_limit='128MB'")
            db.execute("SET threads=1")
            cursor = db.execute(f"SELECT * FROM read_parquet([{quoted}], hive_partitioning=false)")
            names = [item[0] for item in cursor.description]
            target_day = f"{int(month):02d}-{int(day):02d}"
            while rows := cursor.fetchmany(ARQUIVO_NEWS_HF_BATCH_ROWS):
                for values in rows:
                    row = dict(zip(names, values))
                    evidence = str(row.get("date_evidence") or row.get("source_date_evidence") or "").strip()
                    published = verified_index_date(row.get("source_published_at"), evidence,
                                                    row.get("archive_capture_at"))
                    if not published or published[5:] != target_day:
                        continue
                    payload = _remote_news_payload(row)
                    if not payload.get("title") or not (payload.get("ai_summary") or payload.get("summary")):
                        continue
                    payload["year"] = published[:4]
                    payload["source_date_status"] = "metadata_available"
                    # These rows are exported only from the v7 verified-news
                    # partitions. The public Parquet schema keeps the exact
                    # evidence method and publication date, but not the full
                    # per-element evidence list used by local replay records.
                    payload["source_date_verified"] = True
                    payload["source_date_verification"] = INDEX_DATE_PROVENANCE
                    payload["published"] = False
                    payload["source_published_at"] = published
                    payload["source_date_evidence"] = evidence
                    payload["archive_capture_date"] = str(payload.get("archive_capture_at") or "")[:8]
                    yield payload
    except Exception as exc:
        print(f"[Arquivo.pt][HF] Falha ao ler factos remotos ({type(exc).__name__}); a usar cache local.")
        _mark_archive_metadata_error(failure_state, "verified_news_read_failed")


def infer_category_from_text(text, lang):
    normalized = normalize_text(text).lower()
    category_rules = [
        ("DESPORTO" if lang == "pt" else "SPORTS", ["futebol", "football", "sport", "desporto", "ronaldo", "messi"]),
        ("POLITICA" if lang == "pt" else "POLITICS", ["polit", "elei", "govern", "parliament", "presid", "prime minister"]),
        ("CRIME", ["polici", "crime", "morte", "death", "attack", "ataque", "investig", "assass"]),
        ("TECNOLOGIA" if lang == "pt" else "TECHNOLOGY", ["tech", "tecnolog", "iphone", "apple", "google", "spacex", "tesla", "app"]),
        ("ENTRETENIMENTO" if lang == "pt" else "ENTERTAINMENT", ["meme", "viral", "celebr", "cantor", "atriz", "actor", "music", "festival", "gaga", "rihanna", "swift", "kardashian", "beyonc"]),
        ("CULTURA" if lang == "pt" else "CULTURE", ["cultura", "book", "livr", "art", "museum", "teatro"]),
        ("MUNDO" if lang == "pt" else "WORLD", ["war", "guerra", "ukraine", "ucrani", "russia", "israel", "palestin", "world"]),
    ]
    for category, keywords in category_rules:
        if any(keyword in normalized for keyword in keywords):
            return category
    return "ATUALIDADE" if lang == "pt" else "NEWS"




def fetch_publisher_page(art):
    """Read an original article when archive replay is unavailable."""
    from lxml.etree import ParserError
    from urllib.parse import urlsplit, urlunsplit

    url, stamp = art["url"], art["timestamp"]
    try:
        parts = urlsplit(url)
        allowed = _article_domain(url, [{"domain": domain} for domain in NEWS_DOMAINS])
        if (parts.scheme not in ("http", "https") or not allowed or parts.username or parts.password
                or parts.port not in (None, 443 if parts.scheme == "https" else 80)):
            return None, "publisher_not_allowed"
        # Use HTTPS and do not follow redirects to unrelated hosts.
        original = urlunsplit(("https", parts.hostname, parts.path, parts.query, ""))
        with requests.get(original, timeout=(4, 8), stream=True, allow_redirects=False,
                          headers={"User-Agent": "NoticiasDeOntem/1.0 (article verification)"}) as response:
            if response.status_code != 200:
                return None, f"publisher_http_{response.status_code}"
            if "html" not in response.headers.get("Content-Type", "").lower():
                return None, "publisher_unavailable"
            chunks, length = [], 0
            for chunk in response.iter_content(chunk_size=65536):
                length += len(chunk)
                if length > ARQUIVO_REPLAY_HTML_MAX_BYTES:
                    return None, "publisher_too_large"
                chunks.append(chunk)
        page = extract_article(b"".join(chunks), original, stamp, allowed,
                               max_bytes=ARQUIVO_REPLAY_HTML_MAX_BYTES, reject_later_updates=True)
        if not page or not page.get("source_published_at") or not page.get("publication_evidence"):
            return None, "publisher_unverified"
        page.update(source_url=original, source_access_method="publisher")
        return ArchiveNewsIndex.describe(page), ""
    except (requests.RequestException, OSError) as exc:
        return None, f"publisher_{type(exc).__name__}"
    except (ValueError, UnicodeError, ParserError):
        return None, "publisher_unavailable"


def fetch_archive_page(art):
    from lxml.etree import ParserError

    stamp, url = art["timestamp"], art["url"]
    try:
        response = cached_get(f"https://arquivo.pt/noFrame/replay/{stamp}/{url}", timeout=6)
        if response.status_code != 200:
            archive_failure = f"archive_http_{response.status_code}"
            fallback, _ = fetch_publisher_page(art)
            if fallback:
                fallback["_archive_replay_failure"] = archive_failure
                return fallback, ""
            return None, archive_failure
        page = extract_article(response.content, url, stamp, art["domain"],
                               max_bytes=ARQUIVO_REPLAY_HTML_MAX_BYTES)
        if not page:
            return None, "no_article"
        return ArchiveNewsIndex.describe(page), ""
    except (requests.RequestException, OSError) as exc:
        archive_failure = f"archive_{type(exc).__name__}"
        fallback, _ = fetch_publisher_page(art)
        if fallback:
            fallback["_archive_replay_failure"] = archive_failure
            return fallback, ""
        return None, archive_failure
    except (ValueError, UnicodeError, ParserError):
        return None, "archive_invalid_response"


def archive_replay_fetcher():
    """Avoid repeatedly contacting an unavailable archive during one discovery."""
    import threading

    lock = threading.Lock()
    failures = 0
    bypass = False

    def fetch(art):
        nonlocal failures, bypass
        with lock:
            use_publisher = bypass
        if use_publisher:
            return fetch_publisher_page(art)
        page, outcome = fetch_archive_page(art)
        failure = (page or {}).get("_archive_replay_failure") or outcome
        unavailable = failure in {
            "archive_ConnectionError", "archive_ConnectTimeout", "archive_ReadTimeout",
            "archive_Timeout", "archive_SSLError", "archive_ProxyError",
            "archive_ChunkedEncodingError", "archive_http_408", "archive_http_429",
            "archive_http_500", "archive_http_502", "archive_http_503", "archive_http_504",
        }
        with lock:
            failures = failures + 1 if unavailable else 0
            if failures >= 6 and not bypass:
                bypass = True
                print("[Arquivo.pt] Replay indisponível. A verificar as páginas originais dos jornais.", flush=True)
        return page, outcome

    return fetch


def iter_arquivo_news_batches(lang, month, day, max_items=300, target_date=None, force_online=False,
                              replay_completion=None):
    import json
    import re
    from bs4 import BeautifulSoup
    from urllib.parse import urljoin
    try:
        metadata_index = ArchiveNewsIndex(
            os.environ.get(
                "ARQUIVO_NEWS_METADATA_DB",
                str(Path(ARQUIVO_CDXJ_DIR) / "archive_news_metadata.sqlite"),
            )
        )
    except Exception as exc:
        print(f"[{lang}][Índice de metadados] Cache indisponível, a continuar com leitura direta: {exc}")
        metadata_index = None

    if lang == "pt":
        sources = [
            {"domain": "publico.pt", "url": "http://www.publico.pt/"},
            {"domain": "expresso.pt", "url": "http://www.expresso.pt/"},
            {"domain": "cmjornal.pt", "url": "http://www.cmjornal.pt/"},
            {"domain": "sabado.pt", "url": "http://www.sabado.pt/"},
            {"domain": "rtp.pt", "url": "http://www.rtp.pt/noticias/"},
            {"domain": "observador.pt", "url": "https://observador.pt/"},
            {"domain": "jn.pt", "url": "https://www.jn.pt/"},
            {"domain": "dn.pt", "url": "https://www.dn.pt/"},
            {"domain": "sicnoticias.pt", "url": "https://sicnoticias.pt/"},
            {"domain": "noticiasaominuto.com", "url": "https://www.noticiasaominuto.com/"},
            {"domain": "record.pt", "url": "https://www.record.pt/"},
            {"domain": "ojogo.pt", "url": "https://www.ojogo.pt/"},
            {"domain": "abola.pt", "url": "https://www.abola.pt/"},
            {"domain": "caras.pt", "url": "https://caras.pt/"},
            {"domain": "flash.pt", "url": "https://www.flash.pt/"},
            {"domain": "tv7dias.pt", "url": "https://www.tv7dias.pt/"},
            {"domain": "holofote.pt", "url": "https://www.holofote.pt/"},
            {"domain": "selfie.iol.pt", "url": "https://selfie.iol.pt/"},
            {"domain": "lux.iol.pt", "url": "https://lux.iol.pt/"},
            {"domain": "nit.pt", "url": "https://www.nit.pt/"},
            {"domain": "timeout.pt", "url": "https://www.timeout.pt/"},
            {"domain": "blitz.pt", "url": "https://blitz.pt/"},
            {"domain": "mag.sapo.pt", "url": "https://mag.sapo.pt/"},
            {"domain": "visao.pt", "url": "https://visao.pt/"},
            {"domain": "exameinformatica.pt", "url": "https://www.exameinformatica.pt/"},
            {"domain": "activa.pt", "url": "https://activa.pt/"},
            {"domain": "maxima.pt", "url": "https://www.maxima.pt/"},
        ]
    else:
        sources = []

    # Filtro opcional por fontes (popular_site.py --jornal / ARQUIVO_SOURCE_DOMAINS).
    _domain_filter = [item.strip().lower() for item in os.environ.get("ARQUIVO_SOURCE_DOMAINS", "").split(",") if item.strip()]
    if _domain_filter:
        sources = [{"domain": domain, "url": f"https://{domain}/"} for domain in _domain_filter]
    # The known publishers are useful for supplemental live searches. Stored
    # captures must remain searchable across all domains unless explicitly
    # restricted by the operator.
    capture_sources = None if lang == "pt" and not _domain_filter else sources

    # Intervalo inclusivo de anos configurável. O ano final inclui o ano atual.
    year_start = int(os.environ.get("ARQUIVO_SEARCH_YEAR_START", "1996"))
    year_end = int(os.environ.get("ARQUIVO_SEARCH_YEAR_END", str(datetime.now().year)))
    years = list(range(year_start, year_end + 1))
    candidate_articles = []
    seen_urls = set()
    live_staged_candidates = []
    live_staged_pending = []
    staged_keys = set()
    cursor_key = None

    known = []
    if metadata_index:
        try:
            for article in metadata_index.for_day(month, day):
                # The URL heuristic only applies before parsing. It misses
                # legitimate legacy article paths and publisher aliases.
                if (int(article["year"]) in years and lang == "pt"
                        and (not _domain_filter or _article_domain(article["url"], sources))):
                    known.append(article)
        except (OSError, sqlite3.Error) as exc:
            print(f"[Arquivo.pt] Falha ao consultar o índice de publicação: {exc}")
            _mark_archive_metadata_error(replay_completion, "local_verified_news_index_read_failed")
    # Facts uploaded by the progressive enrichment workflow are available on
    # fresh runners even when the local SQLite cache is empty. Local facts win
    # on the same replay key because they may contain newer entity extraction.
    known_keys = {
        ArchiveNewsIndex.key_for(article.get("url", ""), article.get("archive_capture_at", ""))
        for article in known
    }
    remote_known = 0
    for article in iter_hf_verified_news_for_day(
            month, day, years, failure_state=replay_completion):
        # The verified-news dataset currently contains the Portuguese source
        # corpus. Match the local cache's language/domain filter before adding
        # remote rows so an English or source-restricted run cannot widen its
        # candidate set unexpectedly.
        if lang != "pt":
            continue
        try:
            if int(str(article.get("year") or article.get("source_published_at") or "")[:4]) not in years:
                continue
        except (TypeError, ValueError):
            continue
        if _domain_filter and not _article_domain(article.get("url", ""), sources):
            continue
        key = ArchiveNewsIndex.key_for(article.get("url", ""), article.get("archive_capture_at", ""))
        if key in known_keys:
            continue
        known.append(article)
        known_keys.add(key)
        remote_known += 1
    verified_news_urls = _verified_article_url_keys(known, month, day)
    if remote_known:
        print(f"[{lang}][Arquivo.pt][HF] {remote_known} factos verificados recuperados do índice público.")
    # Prioritise previously verified snapshots on a fresh runner. Remote
    # hints never supply a publication date: fetch and parse the page again.
    for record in indexed_captures(ARQUIVO_CDXJ_DIR, month, day):
        item = _capture_candidate(record, capture_sources, seen_urls, month, day, indexed=True)
        if item:
            candidate_articles.append(item)
    # 1. Passagem rápida pelo índice CDXJ local (D:\arquivo_cdxj)
    for year in years:
        cdxj_candidates = load_arquivo_cdxj_candidates_for_day(year, month, day, capture_sources, seen_urls)
        if cdxj_candidates:
            candidate_articles.extend(cdxj_candidates)
            seen_urls.update((str(item["year"]), item["url"]) for item in cdxj_candidates)
            print(f"[{lang}][Arquivo.pt][CDXJ] Ano {year}: {len(cdxj_candidates)} candidatos lidos do indice local.")

    for record in other_captures(ARQUIVO_CDXJ_DIR, month, day):
        item = _capture_candidate(record, capture_sources, seen_urls, month, day)
        if item and item["year"] in years:
            candidate_articles.append(item)

    hf_downloads = {}
    capture_paths = _hf_capture_files_for_day(
        ARQUIVO_CAPTURE_HF_REPO, month, day, years, ARQUIVO_CAPTURE_HF_REVISION,
        failure_state=replay_completion, downloads=hf_downloads,
    ) if ARQUIVO_CAPTURE_HF_REPO and years else []

    def _iter_remote_records():
        """Open both HF metadata streams and yield normalized raw records."""
        from itertools import zip_longest
        hints = iter_hf_publication_hints_for_day(
            month, day, downloads=hf_downloads, failure_state=replay_completion)
        captures = iter_hf_capture_records_for_day(
            month, day, years, paths=capture_paths, downloads=hf_downloads,
            failure_state=replay_completion,
        )
        # Cross-day hints and same-day captures share the replay budget.
        for pair in zip_longest(hints, captures):
            for record in pair:
                if record is None:
                    continue
                try:
                    capture_year = int(record["source_year"]) if "source_year" in record else None
                except (TypeError, ValueError):
                    continue
                record = dict(record)
                record["timestamp"] = record.get("captured_at")
                record["_capture_year"] = capture_year
                yield record

    def _remote_candidate(record, seen=None):
        capture_year = record.get("_capture_year")
        return _capture_candidate(
            record, capture_sources, seen, month, day, capture_year, indexed=False
        )

    def _remote_rank(item):
        return (
            bool(item.get("publication_hint")),
            score_arquivo_candidate(item),
            bool(item.get("verified_pointer")),
            not item.get("uncertain_path"),
            str(item.get("url") or ""),
        )

    def _scan_remote_metadata():
        """Rank all HF metadata with bounded per-year top lanes.

        This pass reads metadata only; no archived page is fetched and the
        shared ``seen_urls`` set is not populated for every row. The selected
        pointers are bounded by the first replay wave size and all other rows
        are reopened by ``_remote_remainder`` below.
        """
        try:
            # _replay_waves sends at most 100 pointers in its first sub-wave;
            # this bounds only the ranked probe, not the eligible remainder.
            probe_size = min(100, max(1, int(max_items)))
        except (TypeError, ValueError):
            probe_size = 100
        lanes = {}
        scanned = 0
        counter = 0
        import heapq
        local_keys = set()

        def consider(item):
            nonlocal counter
            canonical = canonical_article_url(item.get("url"))
            if canonical and canonical in verified_news_urls:
                return
            lane = str(item.get("year") or "0000")
            heap = lanes.setdefault(lane, [])
            rank = _remote_rank(item)
            counter += 1
            entry = (rank, counter, item)
            if len(heap) < probe_size:
                heapq.heappush(heap, entry)
            elif rank > heap[0][0]:
                heapq.heapreplace(heap, entry)

        # Local and staged live pointers must compete in the same first wave.
        # An overlapping remote pointer must not hide a local candidate.
        for item in candidate_articles:
            local_keys.add(_capture_candidate_dedupe_key(item))
            consider(item)
        try:
            for record in _iter_remote_records():
                item = _remote_candidate(record)
                if not item or item["year"] not in years:
                    continue
                scanned += 1
                if _capture_candidate_dedupe_key(item) in local_keys:
                    continue
                consider(item)
        except Exception as exc:
            print(f"[{lang}][Arquivo.pt][HF] Varredura de metadados incompleta ({type(exc).__name__}); a usar o que foi lido.")
            _mark_archive_metadata_error(replay_completion, "capture_metadata_first_pass_failed")
        candidates_by_lane = {
            lane: [item for _rank, _counter, item in sorted(heap, reverse=True)]
            for lane, heap in lanes.items()
        }
        lane_order = sorted(
            candidates_by_lane,
            key=lambda lane: _remote_rank(candidates_by_lane[lane][0]),
            reverse=True,
        )
        selected = []
        selected_keys = set()
        while lane_order and len(selected) < probe_size:
            remaining = []
            for lane in lane_order:
                lane_items = candidates_by_lane[lane]
                if lane_items:
                    item = lane_items.pop(0)
                    key = _capture_candidate_dedupe_key(item)
                    if key not in selected_keys:
                        selected.append(item)
                        selected_keys.add(key)
                if lane_items:
                    remaining.append(lane)
                if len(selected) >= probe_size:
                    break
            lane_order = remaining
        if scanned:
            print(f"[{lang}][Arquivo.pt][HF] {scanned} registos de metadados avaliados; "
                  f"{len(selected)} ponteiros priorizados para a primeira vaga.")
        return selected, selected_keys

    def _remote_remainder(selected_keys):
        """Reopen HF metadata lazily, yielding rows not in the first probe."""
        local_keys = {_capture_candidate_dedupe_key(item) for item in candidate_articles}
        try:
            for record in _iter_remote_records():
                item = _remote_candidate(record)
                if not item or item["year"] not in years:
                    continue
                key = _capture_candidate_dedupe_key(item)
                canonical = canonical_article_url(item.get("url"))
                if key in selected_keys or key in local_keys or canonical in verified_news_urls:
                    continue
                # Do not grow the shared set while replaying the complete HF
                # index. _replay_waves has its own bounded per-run visited set and
                # the durable metadata index handles cross-run idempotency.
                yield item
        except Exception as exc:
            print(f"[{lang}][Arquivo.pt][HF] Segunda passagem de metadados indisponível ({type(exc).__name__}); a continuar com fontes locais.")
            _mark_archive_metadata_error(replay_completion, "capture_metadata_remainder_failed")

    def remote_candidates():
        """Yield ranked first-wave pointers, then the full lazy remainder."""
        selected, selected_keys = _scan_remote_metadata()
        yield from selected
        # The local list includes newly discovered, durably staged pointers.
        # Replaying it here also covers rows below the ranked first wave.
        for item in ordered:
            canonical = canonical_article_url(item.get("url"))
            if (_capture_candidate_dedupe_key(item) not in selected_keys
                    and canonical not in verified_news_urls):
                yield item
        yield from _remote_remainder(selected_keys)

    def mark_live_candidates_persisted(keys):
        persisted = {str(key) for key in keys if key}
        if not persisted or not cursor_key:
            return
        _drop_arquivo_live_candidates(metadata_index, cursor_key, persisted)
        live_staged_candidates[:] = [
            candidate for candidate in live_staged_candidates
            if _arquivo_live_candidate_key(candidate) not in persisted
        ]
        live_staged_pending[:] = [
            candidate for candidate in live_staged_pending
            if _arquivo_live_candidate_key(candidate) not in persisted
        ]
        staged_keys.difference_update(persisted)

    # Restore raw live candidates staged by an interrupted discovery before
    # priming coverage. They are already eligible replay pointers and should
    # not disappear merely because the HF capture stream is empty this run.
    search_terms = [
        term.strip()
        for term in os.environ.get(
            "ARQUIVO_SEARCH_TERMS",
            "Portugal,noticia,futebol,cultura,politica,economia,famosos,celebridades,musica,cinema,televisao,moda,tecnologia,desporto",
        ).split(",")
        if term.strip()
    ]
    rotation_seed = _arquivo_live_rotation_seed(target_date)
    live_years = _rotate_arquivo_live_values(years, rotation_seed)
    live_terms = _rotate_arquivo_live_values(search_terms, rotation_seed + 1)
    cursor_key = _arquivo_live_cursor_key(lang, month, day, years, search_terms, sources)
    live_staged_candidates = _read_arquivo_live_candidates(metadata_index, cursor_key)
    staged_keys = {_arquivo_live_candidate_key(candidate) for candidate in live_staged_candidates}
    for candidate in live_staged_candidates:
        capture_key = (str(candidate.get("year", "")), candidate.get("url", ""))
        if capture_key not in seen_urls:
            candidate_articles.append(candidate)
            seen_urls.add(capture_key)

    # Complementar a descoberta através da pesquisa pública do Arquivo.pt
    # quando o índice de capturas não estiver disponível.
    if (force_online or (not capture_paths and len(candidate_articles) < 100)) and len(known) < 100:
        saved_cursor = _read_arquivo_live_cursor(metadata_index, cursor_key)
        first_year_terms = live_terms
        resume_homepage_only = False
        homepage_start_source = 0
        if saved_cursor and saved_cursor[0] in {str(year) for year in live_years}:
            cursor_year = int(saved_cursor[0])
            year_pos = live_years.index(cursor_year)
            live_years = live_years[year_pos:] + live_years[:year_pos]
            if saved_cursor[1].startswith(_ARQUIVO_LIVE_HOMEPAGE_CURSOR_PREFIX):
                try:
                    homepage_start_source = int(saved_cursor[1][len(_ARQUIVO_LIVE_HOMEPAGE_CURSOR_PREFIX):])
                except (TypeError, ValueError):
                    saved_cursor = None
                else:
                    resume_homepage_only = homepage_start_source >= 0
                    first_year_terms = []
            elif saved_cursor[1] in live_terms:
                term_pos = live_terms.index(saved_cursor[1])
                # Terms before the cursor were completed on an earlier run;
                # leave them for the next full cycle instead of wrapping and
                # making a one-request budget revisit the same year forever.
                first_year_terms = live_terms[term_pos:]
            else:
                saved_cursor = None
        else:
            saved_cursor = None
        cursor_to_save = None
        live_staged_dirty = False
        live_staged_pending = []

        def stage_live_candidate(candidate):
            nonlocal live_staged_dirty
            candidate_key = _arquivo_live_candidate_key(candidate)
            if candidate_key not in staged_keys:
                live_staged_candidates.append(candidate)
                live_staged_pending.append(candidate)
                staged_keys.add(candidate_key)
                live_staged_dirty = True

        def checkpoint_live_cursor(cursor):
            """Persist the next unit only after the current unit is complete.

            Live discovery can be interrupted while the lazy replay consumer is
            suspended.  Saving each completed term/source avoids restarting a
            whole rotation, while keeping the checkpoint before an unprocessed
            unit ensures an interruption never skips its records.
            """
            nonlocal cursor_to_save, live_staged_dirty
            if not cursor:
                return False
            if live_staged_dirty:
                if not _save_arquivo_live_candidates(
                    metadata_index, cursor_key, live_staged_pending
                ):
                    return False
                live_staged_pending.clear()
                live_staged_dirty = False
            cursor_to_save = (str(cursor[0]), str(cursor[1]))
            _save_arquivo_live_cursor(metadata_index, cursor_key, cursor_to_save)
            return True

        if live_years and (first_year_terms or resume_homepage_only):
            checkpoint_live_cursor((
                live_years[0],
                f"{_ARQUIVO_LIVE_HOMEPAGE_CURSOR_PREFIX}{homepage_start_source}"
                if resume_homepage_only else first_year_terms[0],
            ))
        if live_years and (live_terms or resume_homepage_only):
            rotation_detail = (
                f"homepage a partir da fonte {homepage_start_source}."
                if resume_homepage_only else f"termo inicial '{first_year_terms[0]}'."
            )
            print(
                f"[{lang}][Arquivo.pt] Rotação de descoberta: ano inicial {live_years[0]}, {rotation_detail}",
                flush=True,
            )
        textsearch_global_failures = 0
        textsearch_disabled = False
        homepage_global_failures = 0
        homepage_disabled = False
        try:
            live_discovery_budget = float(os.environ.get(
                "ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS",
                str(ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS),
            ))
        except (TypeError, ValueError, OverflowError):
            live_discovery_budget = ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS
        if not math.isfinite(live_discovery_budget):
            live_discovery_budget = ARQUIVO_LIVE_DISCOVERY_TIME_BUDGET_SECONDS
        live_discovery_budget = max(0.0, live_discovery_budget)
        live_discovery_deadline = time.monotonic() + live_discovery_budget
        live_discovery_timed_out = False
        live_discovery_deadline_reported = False

        def live_discovery_expired():
            nonlocal live_discovery_deadline_reported
            if time.monotonic() < live_discovery_deadline:
                return False
            if not live_discovery_deadline_reported:
                live_discovery_deadline_reported = True
                print(
                    f"[{lang}][Arquivo.pt] Limite de {live_discovery_budget:g} segundos "
                    "atingido na descoberta ao vivo; a continuar com índices e capturas guardadas.",
                    flush=True,
                )
            return True

        def live_request_timeout(configured_timeout):
            """Keep each request's existing timeout, capped by the run deadline."""
            remaining = live_discovery_deadline - time.monotonic()
            if remaining <= 0:
                return None
            return min(configured_timeout, remaining)

        def next_textsearch_cursor(year_index, year, term_index, year_terms):
            """Advance failed queries; they reappear after the normal cycle."""
            if term_index + 1 < len(year_terms):
                return year, year_terms[term_index + 1]
            next_year = live_years[(year_index + 1) % len(live_years)]
            return next_year, live_terms[0]

        def next_homepage_cursor(year_index, year, source_index):
            if source_index + 1 < len(sources):
                return year, f"{_ARQUIVO_LIVE_HOMEPAGE_CURSOR_PREFIX}{source_index + 1}"
            next_year = live_years[(year_index + 1) % len(live_years)]
            return next_year, (live_terms[0] if live_terms else f"{_ARQUIVO_LIVE_HOMEPAGE_CURSOR_PREFIX}0")

        for year_index, year in enumerate(live_years):
            if live_discovery_expired():
                live_discovery_timed_out = True
                break
            print(f"[{lang}][Arquivo.pt] A pesquisar no ano {year} para o dia {month:02d}-{day:02d}...")
            all_extracted = []
            date_str = f"{year}{month:02d}{day:02d}"
            textsearch_url = "https://arquivo.pt/textsearch"
            year_textsearch_failures = 0
            resume_this_homepage = resume_homepage_only and year_index == 0
            year_terms = [] if resume_this_homepage else (
                first_year_terms if year_index == 0 else live_terms
            )
            year_textsearch_complete = bool(year_terms) or resume_this_homepage
            homepage_complete = True

            if textsearch_disabled:
                print(f"[{lang}][Arquivo.pt] Textsearch desativado neste run apos demasiados timeouts. A usar homepage/capas no ano {year}.")
                year_textsearch_complete = False
            else:
                for term_index, term in enumerate(year_terms):
                    params = {
                        "q": term,
                        "from": f"{date_str}000000",
                        "to": f"{date_str}235959",
                        "itemsPerPage": 50
                    }
                    request_timeout = live_request_timeout(ARQUIVO_TEXTSEARCH_TIMEOUT)
                    if request_timeout is None:
                        live_discovery_timed_out = True
                        year_textsearch_complete = False
                        break
                    try:
                        res = cached_get(textsearch_url, params=params, timeout=request_timeout)
                    except Exception as exc:
                        year_textsearch_failures += 1
                        textsearch_global_failures += 1
                        year_textsearch_complete = False
                        checkpoint_live_cursor(next_textsearch_cursor(
                            year_index, year, term_index, year_terms
                        ))
                        print(f"[{lang}][Arquivo.pt] Falha no termo '{term}' no ano {year}: {exc}")
                        if textsearch_global_failures >= ARQUIVO_TEXTSEARCH_GLOBAL_FAILURE_LIMIT:
                            textsearch_disabled = True
                            print(f"[{lang}][Arquivo.pt] Textsearch pausado após {textsearch_global_failures} falhas consecutivas; a seleção prossegue com índices e capturas disponíveis.")
                            break
                        if year_textsearch_failures >= ARQUIVO_TEXTSEARCH_MAX_FAILURES_PER_YEAR:
                            break
                        continue

                    if res.status_code != 200:
                        if res.status_code >= 500 or res.status_code == 429:
                            year_textsearch_failures += 1
                            textsearch_global_failures += 1
                            year_textsearch_complete = False
                            checkpoint_live_cursor(next_textsearch_cursor(
                                year_index, year, term_index, year_terms
                            ))
                            if textsearch_global_failures >= ARQUIVO_TEXTSEARCH_GLOBAL_FAILURE_LIMIT:
                                textsearch_disabled = True
                                print(f"[{lang}][Arquivo.pt] Textsearch pausado após {textsearch_global_failures} falhas consecutivas; a seleção prossegue com índices e capturas disponíveis.")
                                break
                            if year_textsearch_failures >= ARQUIVO_TEXTSEARCH_MAX_FAILURES_PER_YEAR:
                                break
                        else:
                            textsearch_global_failures = 0
                        if not (res.status_code >= 500 or res.status_code == 429):
                            checkpoint_live_cursor(next_textsearch_cursor(
                                year_index, year, term_index, year_terms
                            ))
                        continue

                    # Reset the circuit breaker after any successful response.
                    textsearch_global_failures = 0

                    data = json.loads(res.text)
                    response_items = data.get("responseItems") or data.get("response_items") or []

                    for item in response_items:
                        title = item.get("title", "").strip()
                        url = item.get("originalURL", "").strip()
                        timestamp = item.get("tstamp", "").strip()

                        if not title or len(title) < 15:
                            continue

                        path = url.lower()
                        exclude = [
                            "/opiniao/", "/editorial/", "/tag/",
                            "/autor/", "/comentarios/", "/page/", "/feed/", "/wp-json/",
                            "/wp-admin/", "/comments/", "/blogs/", "/opinion/"
                        ]
                        if any(x in path for x in exclude):
                            continue

                        include = [
                            "/politica/", "/economia/", "/desporto/", "/sociedade/", "/cultura/", "/local/", "/insolito/",
                            "/gente/", "/bizarro/", "/curioso/", "/famosos/", "/vida/",
                            "/champions/", "/mundial/", "/euro/", "/espetaculo/", "/entertainment/",
                            "/showbiz/", "/sport/", "/lifestyle/", "/odd/", "/weird/", "/bizarre/",
                            "/noticias/", "/pais/", "/mundo/"
                        ]

                        is_article = (
                            "/noticia/" in path
                            or "/article/" in path
                            or path.endswith(".html")
                            or any(x in path for x in include)
                            or ".asp" in path
                            or "/jornal/noticia/" in path
                            or "/shownews.asp" in path
                        )

                        if is_article:
                            matched_domain = None
                            for source in sources:
                                if source["domain"] in path:
                                    matched_domain = source["domain"]
                                    break
                            if not matched_domain:
                                continue

                            capture_key = (str(year), url)
                            if capture_key not in seen_urls:
                                all_extracted.append({
                                    "url": url,
                                    "title": f"[{year}] {title}",
                                    "snippet": item.get("snippet", "") or item.get("text", ""),
                                    "timestamp": timestamp,
                                    "domain": matched_domain,
                                    "year": year
                                })
                                seen_urls.add(capture_key)
                                stage_live_candidate(all_extracted[-1])

                    if term_index + 1 < len(year_terms):
                        checkpoint_live_cursor((year, year_terms[term_index + 1]))
                    else:
                        # Keep the final term as the checkpoint until the
                        # optional homepage pass for this year completes.
                        checkpoint_live_cursor((year, term))

            if not all_extracted:
                homepage_complete = False
            homepage_resume_index = homepage_start_source if resume_this_homepage else 0
            if not all_extracted and not homepage_disabled:
                # Mark the source being fetched before parsing it.  This is
                # also the first checkpoint when no textsearch terms exist.
                checkpoint_live_cursor((
                    year,
                    f"{_ARQUIVO_LIVE_HOMEPAGE_CURSOR_PREFIX}{homepage_resume_index}",
                ))
            if not all_extracted and not homepage_disabled and not live_discovery_expired():
                homepage_complete = True
                year_homepage_failures = 0
                for src_index, src in enumerate(sources):
                    if src_index < homepage_resume_index:
                        continue
                    if year_homepage_failures >= ARQUIVO_HOMEPAGE_MAX_FAILURES_PER_YEAR:
                        homepage_complete = False
                        break
                    if (
                        homepage_global_failures >= ARQUIVO_HOMEPAGE_GLOBAL_FAILURE_LIMIT
                    ):
                        homepage_disabled = True
                        homepage_complete = False
                        print(f"[{lang}][Arquivo.pt] Replay de homepage pausado após falhas consecutivas; a seleção prossegue com índices e capturas disponíveis.")
                        break
                    homepage_replay_url = f"https://arquivo.pt/noFrame/replay/{date_str}120000/{src['url']}"
                    request_timeout = live_request_timeout(ARQUIVO_HOMEPAGE_TIMEOUT)
                    if request_timeout is None:
                        live_discovery_timed_out = True
                        homepage_complete = False
                        break
                    try:
                        home_res = cached_get(homepage_replay_url, timeout=request_timeout)
                    except Exception:
                        year_homepage_failures += 1
                        homepage_global_failures += 1
                        homepage_complete = False
                        checkpoint_live_cursor(next_homepage_cursor(year_index, year, src_index))
                        if homepage_global_failures >= ARQUIVO_HOMEPAGE_GLOBAL_FAILURE_LIMIT:
                            homepage_disabled = True
                            homepage_complete = False
                            print(f"[{lang}][Arquivo.pt] Replay de homepage pausado após falhas consecutivas; a seleção prossegue com índices e capturas disponíveis.")
                            break
                        continue
                    if home_res.status_code != 200:
                        if home_res.status_code >= 500 or home_res.status_code == 429:
                            year_homepage_failures += 1
                            homepage_global_failures += 1
                            homepage_complete = False
                            checkpoint_live_cursor(next_homepage_cursor(year_index, year, src_index))
                            if homepage_global_failures >= ARQUIVO_HOMEPAGE_GLOBAL_FAILURE_LIMIT:
                                homepage_disabled = True
                                print(f"[{lang}][Arquivo.pt] Replay de homepage pausado após falhas consecutivas; a seleção prossegue com índices e capturas disponíveis.")
                                break
                        else:
                            homepage_global_failures = 0
                        if home_res.status_code != 200:
                            checkpoint_live_cursor(next_homepage_cursor(year_index, year, src_index))
                        continue

                    homepage_global_failures = 0

                    soup = BeautifulSoup(home_res.content, "html.parser")
                    for anchor in soup.find_all("a"):
                        title = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)).strip()
                        href = (anchor.get("href") or "").strip()
                        if not href or len(title) < 18:
                            continue

                        timestamp = date_str + "120000"
                        replay_match = re.search(r"/replay/(\d{14})/(https?://.+)$", href)
                        if replay_match:
                            timestamp = replay_match.group(1)
                            url = replay_match.group(2)
                        else:
                            url = urljoin(src["url"], href)

                        path = url.lower()
                        capture_key = (str(year), url)
                        if src["domain"] not in path or capture_key in seen_urls:
                            continue

                        exclude = [
                            "/opiniao/", "/editorial/", "/tag/", "/autor/", "/comentarios/",
                            "/page/", "/feed/", "/wp-json/", "/wp-admin/", "/comments/",
                            "/blogs/", "/opinion/"
                        ]
                        if any(x in path for x in exclude):
                            continue

                        include = [
                            "/politica/", "/economia/", "/desporto/", "/sociedade/", "/cultura/",
                            "/local/", "/insolito/", "/gente/", "/bizarro/", "/curioso/",
                            "/famosos/", "/vida/", "/champions/", "/mundial/", "/euro/",
                            "/espetaculo/", "/entertainment/", "/showbiz/", "/sport/",
                            "/lifestyle/", "/odd/", "/weird/", "/bizarre/", "/noticias/",
                            "/pais/", "/mundo/"
                        ]
                        is_article = (
                            "/noticia/" in path
                            or "/article/" in path
                            or path.endswith(".html")
                            or any(x in path for x in include)
                            or ".asp" in path
                            or "/jornal/noticia/" in path
                            or "/shownews.asp" in path
                        )
                        if not is_article:
                            continue

                        all_extracted.append({
                            "url": url,
                            "title": f"[{year}] {title}",
                            "snippet": title,
                            "timestamp": timestamp,
                            "domain": src["domain"],
                            "year": year
                        })
                        seen_urls.add(capture_key)
                        stage_live_candidate(all_extracted[-1])
                    checkpoint_live_cursor(next_homepage_cursor(year_index, year, src_index))

            if all_extracted:
                candidate_articles.extend(all_extracted)
                print(f"[{lang}][Arquivo.pt] Ano {year}: Obtidos {len(all_extracted)} links candidatos. Seguindo para o proximo ano...")

            if year_textsearch_complete and homepage_complete and live_terms:
                next_year = live_years[(year_index + 1) % len(live_years)]
                checkpoint_live_cursor((next_year, live_terms[0]))
            if live_discovery_timed_out or live_discovery_expired():
                live_discovery_timed_out = True
                break
            if (
                textsearch_disabled
                and homepage_disabled
            ):
                break

        _save_arquivo_live_cursor(metadata_index, cursor_key, cursor_to_save)

    # Group alternative local captures, without permanently discarding changes
    # to a URL. A live-discovery deadline only stops the optional fallback;
    # local/remote capture iterators still flow into replay, so records from
    # years not reached in this run remain eligible on a later run. Remote
    # capture-index rows stay lazy so a large day does not become one
    # in-memory candidate list.
    primary, ordered, alternatives = set(), [], []
    ranked = select_arquivo_candidate_pool(candidate_articles, max_total=0)
    ranked.sort(key=lambda pair: (not pair[1].get("verified_pointer"), bool(pair[1].get("uncertain_path"))))
    for _, art in ranked:
        canonical = canonical_article_url(art["url"])
        if canonical in primary and not art.get("verified_pointer"):
            alternatives.append(art)
        else:
            primary.add(canonical)
            ordered.append(art)
    ordered.extend(alternatives)
    # Keep the scored order for most requests. Rotating the entire list used
    # to discard that order and spend most of the replay budget on arbitrary
    # pages. Interleave a rotating exploration stream so every capture remains
    # eligible, including those with weak or missing URL hints.
    if ordered:
        try:
            rotation_step = max(1, int(os.environ.get("ARQUIVO_REPLAY_MAX_PER_EDITION", "12000")))
        except ValueError:
            rotation_step = 12000
        rotation = (datetime.now().date().toordinal() * rotation_step) % len(ordered)
        from itertools import chain, islice
        prioritized = ordered
        ordered, seen_entries = [], set()
        high = iter(range(len(prioritized)))
        explore = chain(range(rotation, len(prioritized)), range(rotation))
        while len(ordered) < len(prioritized):
            for stream, count in ((high, 3), (explore, 1)):
                for index in islice(stream, count):
                    if index not in seen_entries:
                        seen_entries.add(index)
                        ordered.append(prioritized[index])
        print(f"[{lang}][Arquivo.pt] Exploração rotativa: {rotation}/{len(ordered)} candidatos.",
              flush=True)
    print(f"[{lang}][Arquivo.pt] {len(candidate_articles)} capturas analisadas localmente, "
          f"{len(known)} artigos já datados, {len(primary)} endereços distintos.")
    # Rank remote metadata before the first editorial batch. The verified
    # cache alone must not end selection before raw archive candidates compete.
    # Replay still verifies the original page and publication date.
    replay_kwargs = ({"completion_state": replay_completion}
                     if replay_completion is not None else {})
    yield from _replay_waves(
        remote_candidates(), known, metadata_index, archive_replay_fetcher(),
        month, day, max_items, known_already_yielded=False,
        on_replay_persisted=mark_live_candidates_persisted,
        replay_cursor_key=(cursor_key if os.environ.get("ARQUIVO_REPLAY_RESUME_CURSOR") == "1" else None),
        **replay_kwargs,
    )


def _replay_waves(ordered, known, index, fetch, month, day, max_items, *,
                  known_already_yielded=False, on_replay_persisted=None,
                  completion_state=None, replay_cursor_key=None):
    """Explore new material on every edition, even if the cache alone could fill both slots."""
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from urllib.parse import urlsplit
    import time
    try:
        workers = min(16, max(1, int(os.environ.get("ARQUIVO_REPLAY_WORKERS", "6"))))
    except ValueError:
        workers = 6
    worker_floor = min(workers, 3)
    adaptive_workers = os.getenv("ARQUIVO_REPLAY_ADAPTIVE_WORKERS", "1").strip().lower() not in {
        "0", "false", "no", "off",
    }
    size = max(1, max_items)
    try:
        run_limit = max(1, int(os.environ.get("ARQUIVO_REPLAY_MAX_PER_EDITION", "12000")))
    except ValueError:
        run_limit = 12000
    try:
        time_limit = max(60, int(os.environ.get("ARQUIVO_REPLAY_TIME_BUDGET_SECONDS", "5400")))
    except ValueError:
        time_limit = 5400
    replay_started = time.monotonic()
    pending = [] if known_already_yielded else list(known)
    wanted = f"{month:02d}-{day:02d}"
    # Fresh runners may know verified facts from the public HF dataset without
    # having those rows in the local SQLite replay state. Mark their exact
    # snapshots visited while leaving alternative captures eligible.
    visited = {
        ArchiveNewsIndex.key_for(article.get("url", ""), article.get("archive_capture_at", ""))
        for article in known
    }
    # The archive metadata index already persists a cursor table for live
    # discovery.  Reuse its durable storage for replay boundaries, but only
    # when it can also tell us which earlier temporary failures are due.  A
    # cursor without that due set could permanently skip a failed capture.
    replay_cursor = _read_arquivo_replay_cursor(index, replay_cursor_key)
    replay_due_reader = getattr(index, "replay_due", None) if index else None
    replay_cursor_writer = getattr(index, "set_replay_cursor", None) if index else None
    replay_cursor_enabled = bool(
        replay_cursor_key and callable(replay_due_reader) and callable(replay_cursor_writer)
    )
    replay_cursor_flags = {}
    processed = deferred = replayed = 0
    stop_reason = ""
    recent_overload = []
    consecutive_overload = 0
    archive_overload_statuses = {
        "archive_ConnectionError", "archive_ConnectTimeout", "archive_ReadTimeout",
        "archive_Timeout", "archive_SSLError", "archive_ProxyError",
        "archive_ChunkedEncodingError", "archive_http_408", "archive_http_429",
        "archive_http_500", "archive_http_502", "archive_http_503", "archive_http_504",
    }
    blocked_publishers = set()
    blocked_publishers_lock = threading.Lock()

    # Verified article facts are already safe to use: their original
    # publication date was checked when they entered the index. Emit them
    # before contacting the remote replay service so editorial triage can
    # make durable progress even when Archive.pt is temporarily unavailable.
    # The remaining capture pointers still flow through the normal complete
    # discovery path below; this does not mark the archive scan complete.
    if pending:
        already_verified = pending
        pending = []
        yielded_at = time.monotonic()
        yield already_verified
        replay_started += time.monotonic() - yielded_at

    def publisher_host(candidate):
        host = str(candidate.get("domain", "") or "").strip().casefold()
        if not host:
            host = (urlsplit(str(candidate.get("url", "") or "")).hostname or "").casefold()
        return host.removeprefix("www.")

    def fetch_candidate(candidate):
        host = publisher_host(candidate)
        with blocked_publishers_lock:
            if host and host in blocked_publishers:
                return None, "publisher_blocked"
        page, outcome = fetch(candidate)
        if outcome == "publisher_http_403" and host:
            with blocked_publishers_lock:
                blocked_publishers.add(host)
        return page, outcome

    def unseen():
        nonlocal processed, deferred, replayed, stop_reason
        ordered_iter = iter(ordered)
        skipping_to_cursor = replay_cursor_enabled and bool(replay_cursor)
        while True:
            if replayed >= run_limit:
                stop_reason = f"limite de {run_limit} capturas novas"
                return
            if time.monotonic() - replay_started >= time_limit:
                stop_reason = f"limite de {time_limit} segundos"
                return
            block = {}
            consumed = 0
            for candidate in islice(ordered_iter, min(900, run_limit - replayed)):
                consumed += 1
                key = ArchiveNewsIndex.key_for(candidate["url"], candidate["timestamp"])
                if key not in visited:
                    block[key] = candidate
                    visited.add(key)
            if not consumed:
                return
            # A full block can consist of known or duplicate snapshots. Keep
            # walking the index so unseen captures farther down remain reachable.
            if not block:
                continue
            done, later = set(), set()
            if index:
                done, later = index.replay_state(list(block))
            processed += len(done)
            deferred += len(later)
            due = set()
            if skipping_to_cursor:
                try:
                    due = set(replay_due_reader(list(block)))
                except Exception as exc:
                    # Do not risk skipping a temporary failure if the due
                    # query is unavailable. Restart this scan from the prefix.
                    print(f"[Arquivo.pt] Estado de tentativas do replay indisponível ({type(exc).__name__}); "
                          "a repetir o prefixo.", flush=True)
                    skipping_to_cursor = False
                    due = set()
            if on_replay_persisted and done:
                # `later` is a temporary/deferred replay attempt and must
                # remain staged for a future retry. `done` is already durable
                # in either articles or a terminal no_article record.
                on_replay_persisted(done)
            for key, candidate in block.items():
                if time.monotonic() - replay_started >= time_limit:
                    stop_reason = f"limite de {time_limit} segundos"
                    return
                if key in done or key in later:
                    if skipping_to_cursor and key == replay_cursor:
                        # The boundary itself was already durable. Continue
                        # with the suffix, while due keys before it remain
                        # eligible for a retry in this run.
                        skipping_to_cursor = False
                    continue
                if skipping_to_cursor:
                    if key == replay_cursor or key in due:
                        # A due retry before the boundary is intentionally
                        # replayed. If it is the boundary, the following
                        # candidates belong to the normal suffix.
                        replay_cursor_flags[key] = False
                        if key == replay_cursor:
                            skipping_to_cursor = False
                        replayed += 1
                        yield key, candidate
                        continue
                    # A new candidate inserted before the stored boundary is
                    # not safe to skip. Process it, but do not move the cursor
                    # backwards while the old prefix is being drained.
                    replay_cursor_flags[key] = False
                    replayed += 1
                    yield key, candidate
                    continue
                replay_cursor_flags[key] = True
                replayed += 1
                yield key, candidate

    from itertools import islice, chain
    waiting = unseen()
    initial = True
    while True:
        # A warm run still visits unseen snapshots before sending stories to
        # triage. It need not wait for a full cold-start wave to do so.
        batch = []
        if initial:
            initial = False
            for entry in waiting:
                if not entry[1].get("verified_pointer"):
                    waiting = chain((entry,), waiting)
                    break
                batch.append(entry)
        # Keep each replay wave small even on a cold run. A single large batch
        # can outlive the run time budget before the next budget check, leaving
        # the remaining captures unprocessed until another execution.
        batch.extend(islice(waiting, min(size, 100)))
        if not batch:
            if deferred and not stop_reason:
                stop_reason = "capturas adiadas por erros temporários ou limites de acesso"
            if pending:
                yield pending
            if completion_state is not None:
                metadata_errors = completion_state.get("metadata_errors") or []
                completion_state["complete"] = not bool(stop_reason) and deferred == 0 and not metadata_errors
                completion_state["stop_reason"] = (
                    stop_reason or ("archive_metadata_incomplete" if metadata_errors else "")
                )
            if stop_reason:
                print(f"[Arquivo.pt] {stop_reason} atingido após {replayed} novas capturas recuperadas; "
                      "as restantes continuam elegíveis para execuções futuras.", flush=True)
            print(
                f"[Arquivo.pt] {processed} capturas já analisadas e ignoradas pela cache; "
                f"{deferred} capturas adiadas para nova tentativa nesta execução."
            )
            return
        failures = empty = missing = forbidden = publisher_blocked = 0
        circuit_open = False
        pos = 0
        while pos < len(batch):
            if time.monotonic() - replay_started >= time_limit:
                stop_reason = f"limite de {time_limit} segundos"
                break
            # Bound in-flight work to one request per worker. Slow archive
            # responses must not keep an entire wave alive past the deadline.
            # Do not dispatch extra requests past the circuit-breaker limit.
            # When failures are consecutive, cap the next concurrent part to
            # the number of failures still needed to open the circuit.
            until_circuit = max(1, 12 - consecutive_overload)
            part = batch[pos:pos + min(workers, until_circuit)]
            pages, attempts = [], []
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for (key, _), (page, outcome) in zip(
                    part, pool.map(fetch_candidate, [a for _, a in part])
                ):
                    if page:
                        pages.append(page)
                    else:
                        if outcome == "no_article":
                            empty += 1
                        elif outcome in {"archive_http_404", "publisher_http_404", "http_404"}:
                            missing += 1
                        elif outcome in {"archive_http_403", "publisher_http_403", "http_403"}:
                            forbidden += 1
                            failures += 1
                        elif outcome == "publisher_blocked":
                            publisher_blocked += 1
                            failures += 1
                        else:
                            failures += 1
                        attempts.append((key, outcome, retry_time(outcome)))
            if index:
                pages = index.put_many(pages, attempts=attempts, return_pages=True)
            if replay_cursor_enabled:
                # The index has now durably recorded every result in this
                # batch. Advance only through normal suffix entries. Due
                # retries drained before the boundary never move it backwards.
                suffix_keys = [
                    key for key, _candidate in part
                    if replay_cursor_flags.pop(key, False)
                ]
                if suffix_keys:
                    _save_arquivo_replay_cursor(
                        index, replay_cursor_key, suffix_keys[-1]
                    )
            # Include new retryable misses in the run summary as soon as their
            # retry schedule has been persisted. They will not be revisited in
            # this run because their keys are already marked visited.
            deferred += sum(1 for _, _, retry_at in attempts if retry_at > int(time.time()))
            if on_replay_persisted:
                persisted = {
                    ArchiveNewsIndex.key_for(page["url"], page["archive_capture_at"])
                    for page in pages
                }
                persisted.update(
                    key for key, outcome, _ in attempts if outcome == "no_article"
                )
                # HTTP 404 is deliberately retained: retry_time() defers it
                # until the HTTP cache expires, so the archived snapshot may
                # still become available later.
                on_replay_persisted(persisted)
            pending.extend(page for page in pages if page["source_published_at"][5:10] == wanted)
            # Only explicit Archive.pt transport/overload responses contribute
            # to archive-wide backoff. Publisher and capture-specific failures
            # must not collapse the global replay pool.
            failed_keys = {key for key, status, _ in attempts if status in archive_overload_statuses}
            for key, _ in part:
                consecutive_overload = consecutive_overload + 1 if key in failed_keys else 0
            if consecutive_overload >= 12:
                circuit_open = True
                print("[Arquivo.pt] Serviço temporariamente limitado. A usar os artigos já verificados; "
                      "as capturas adiadas serão tentadas numa execução futura.", flush=True)
                pos += len(part)
                break
            recent_overload.extend(key in failed_keys for key, _ in part)
            recent_overload = recent_overload[-12:]
            overloaded = sum(recent_overload)
            # A few unrelated publisher failures must not repeatedly collapse
            # the archive-wide pool. Require sustained failures in a full
            # window and keep at least three workers unless the run explicitly
            # configured fewer. The circuit breaker above still stops a truly
            # unavailable archive after consecutive failures.
            if adaptive_workers and len(recent_overload) >= 12 and overloaded >= 9:
                reduced_workers = max(worker_floor, workers // 2)
                did_reduce = reduced_workers < workers
                if did_reduce:
                    workers = reduced_workers
                    print(f"[Arquivo.pt] {overloaded} pedidos limitados ou demorados. "
                          f"A reduzir para {workers} em simultâneo.")
                recent_overload.clear()
            pos += len(part)
        summary = (f"[Arquivo.pt] Lote de {pos} capturas: {len(pending)} páginas do dia, "
                   f"{empty} sem artigo, {missing} HTTP 404, {forbidden} HTTP 403, "
                   f"{publisher_blocked} adiadas para este editor, {failures} falhas temporárias; "
                   f"{processed} já analisadas e ignoradas pela cache, "
                   f"{deferred} adiadas para nova tentativa nesta execução.")
        if failures == len(batch) and not pending and len(batch) >= 100:
            summary += " Lote indisponível; tentativas adiadas para retoma posterior."
        print(summary, flush=True)
        # Editorial processing may take minutes while this generator is
        # suspended. Charge the replay budget only for retrieval work.
        yielded_at = time.monotonic()
        yield pending
        replay_started += time.monotonic() - yielded_at
        if circuit_open:
            stop_reason = "circuito temporário do arquivo aberto"
            if completion_state is not None:
                completion_state["complete"] = False
                completion_state["stop_reason"] = (
                    stop_reason or ("archive_metadata_incomplete"
                                    if completion_state.get("metadata_errors") else "")
                )
            return
        if failures == len(batch) and not pending and len(batch) >= 100:
            stop_reason = "lote integralmente indisponível"
            if completion_state is not None:
                completion_state["complete"] = False
                completion_state["stop_reason"] = stop_reason
            print(f"[Arquivo.pt] {stop_reason}; trabalho verificado preservado para a revisão parcial.",
                  flush=True)
            return
        pending = []

def get_today_news_from_arquivo(lang, month, day, max_items=300, target_date=None, force_online=False):
    batches = iter_arquivo_news_batches(lang, month, day, max_items, target_date, force_online)
    return next((batch for batch in batches if batch), [])


def get_event_historical_news(lang, search_keywords):
    from archive_storage import load_all_posts
    try:
        all_posts = load_all_posts(lang)
    except Exception as e:
        print(f"Erro ao carregar todos os posts do arquivo: {e}")
        return []
        
    matching = []
    for item in all_posts:
        if item.get("published", False):
            continue

        texts = []
        for key in ["global_context", "raw_caption", "title", "ai_summary"]:
            if item.get(key):
                texts.append(str(item[key]))
        options = item.get("options", [])
        if options and isinstance(options, list):
            for opt in options:
                if opt.get("title"):
                    texts.append(str(opt["title"]))
                if opt.get("summary"):
                    texts.append(str(opt["summary"]))
        
        full_text = " ".join(texts).lower()
        
        matched = False
        for kw in search_keywords:
            if kw.lower() in full_text:
                matched = True
                break
        if matched:
            matching.append(item)
            
    return matching


def mark_items_as_published(lang, items_to_mark):
    if not items_to_mark:
        return

    by_block = {}
    for item in items_to_mark:
        month = int(item["date"][5:7])
        day = int(item["date"][8:10])
        block_id = block_id_for_month_day(month, day)
        by_block.setdefault(block_id, []).append(item)

    for block_id, daily_items in by_block.items():
        shortcodes_to_mark = set()
        for daily_item in daily_items:
            shortcodes_to_mark.update(daily_item.get("shortcodes", []))

        posts = load_block(lang, block_id)
        for post in posts:
            if shortcodes_to_mark.intersection(set(post.get("shortcodes", []))):
                post["published"] = True
        save_block(lang, block_id, posts)

    print(f"[{lang}] Noticia(s) marcadas como 'published'.")


def persist_published_history_record(post, option, *, lang, edition_date, slot,
                                     platform, result, published_at=None):
    """Persist one confirmed social publication in the durable history ledger.

    This is intentionally called only after the platform reports success.  The
    helper keeps publication-history failures visible without turning an
    already successful external post into a second send attempt.  The next
    workflow run can reconcile the queue/ledger and the cleanup command also
    performs a queue migration before deleting old rows.
    """

    from published_history import append_published_record, make_publication_record

    try:
        published_at = published_at or datetime.now().isoformat()
        record = make_publication_record(
            post or {"id": f"{lang}_{edition_date}_{slot}", "lang": lang,
                     "date": edition_date, "slot": slot},
            option or {},
            locale=lang,
            edition_date=edition_date,
            slot=slot,
            platform=platform,
            result=result,
            published_at=published_at,
        )
        saved = append_published_record(record)
        print(f"[{lang}] Histórico durável atualizado para {saved.get('identity', '?')}.")
        return saved
    except Exception as exc:
        # The platform post has already succeeded.  Keep the queue update and
        # expose the ledger problem for the workflow log instead of silently
        # losing the failure or attempting a duplicate social publication.
        print(f"[{lang}] ERRO ao guardar histórico durável: {type(exc).__name__}: {exc}")
        return None


def is_within_posting_hours(lang):
    """Verifica se o momento atual (hora de Portugal Europe/Lisbon) esta dentro das janelas,
    com 60 minutos de tolerancia apos o fim de cada janela (ate 14:30 e 22:30):
    a run das 13:30/21:30 so chega ao script depois do checkout e do pip install,
    por isso comecaria quase sempre depois do fim da janela e o slot ficaria perdido.
    Na tolerancia, o alvo e a hora de forca ja passaram sempre, por isso um slot
    pendente publica logo nessa run.
    - Janela 1 (Manha): 08:00 as 14:30 (480 a 870 minutos)
    - Janela 2 (Tarde/Noite): 17:00 as 22:30 (1020 a 1350 minutos)
    Compativel automaticamente com horario de inverno (WET, UTC+0) e verao (WEST, UTC+1).
    """
    try:
        tz = ZoneInfo("Europe/Lisbon")
        local_now = datetime.now(tz)
        current_mins = local_now.hour * 60 + local_now.minute
        in_morning = 8 * 60 <= current_mins <= 14 * 60 + 30
        in_evening = 17 * 60 <= current_mins <= 22 * 60 + 30
        return in_morning or in_evening
    except Exception:
        return True


def load_publish_state(filepath="publish_state.json"):
    default = {
        "pt": {
            "date": "",
            "morning_target_time": "10:30",
            "evening_target_time": "19:00",
            "instagram": {"morning_posted": False, "evening_posted": False, "morning_attempted": False, "evening_attempted": False, "morning_story_posted": False, "evening_story_posted": False, "last_post_time": None},
            "facebook": {"morning_posted": False, "evening_posted": False, "morning_attempted": False, "evening_attempted": False, "morning_story_posted": False, "evening_story_posted": False, "last_post_time": None},
        },
        "en": {
            "date": "",
            "morning_target_time": "10:30",
            "evening_target_time": "19:00",
            "instagram": {"morning_posted": False, "evening_posted": False, "morning_attempted": False, "evening_attempted": False, "morning_story_posted": False, "evening_story_posted": False, "last_post_time": None},
            "facebook": {"morning_posted": False, "evening_posted": False, "morning_attempted": False, "evening_attempted": False, "morning_story_posted": False, "evening_story_posted": False, "last_post_time": None},
        },
    }
    if not os.path.exists(filepath):
        return default
    with open(filepath, "r", encoding="utf-8") as f:
        try:
            state = json.load(f)
        except json.JSONDecodeError:
            return default
    # Migrate old flat state to per-platform structure
    for lang in ("pt", "en"):
        if lang not in state:
            state[lang] = default[lang]
            continue
        lang_state = state[lang]
        if "date" not in lang_state:
            lang_state["date"] = ""
        if "instagram" not in lang_state:
            lang_state["instagram"] = {
                "morning_posted": bool(lang_state.get("morning_posted", False)),
                "evening_posted": bool(lang_state.get("afternoon_posted", False)),
                "last_post_time": lang_state.get("last_post_time"),
            }
        if "facebook" not in lang_state:
            lang_state["facebook"] = {
                "morning_posted": bool(lang_state.get("morning_posted", False)),
                "evening_posted": bool(lang_state.get("afternoon_posted", False)),
                "last_post_time": lang_state.get("last_post_time"),
            }
    for lang in ("pt", "en"):
        for pname in ("instagram", "facebook"):
            pstate = state.get(lang, {}).get(pname, {})
            if isinstance(pstate, dict):
                pstate.setdefault("morning_attempted", False)
                pstate.setdefault("evening_attempted", False)
                pstate.setdefault("morning_story_posted", False)
                pstate.setdefault("evening_story_posted", False)
    return state


def save_publish_state(state, filepath="publish_state.json"):
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=4)


def _selected_for_publication(entry):
    options = entry.get("options") or []
    idx = entry.get("selected_option", 0)
    if (type(idx) is not int or not isinstance(options, list) or not 0 <= idx < len(options)
            or not isinstance(options[idx], dict)):
        return {}
    return options[idx]


def _cover_artifact_ready(option):
    """Require a usable image reference and traceable image provenance."""
    from urllib.parse import urlparse

    image_url = str(option.get("image_url") or "").strip()
    local_image = str(option.get("local_image_path") or "").strip()
    image_url_ok = False
    if image_url:
        parsed = urlparse(image_url)
        image_url_ok = parsed.scheme == "https" and bool(parsed.netloc)
    local_image_ok = bool(local_image and Path(local_image).is_file())
    if not (image_url_ok or local_image_ok):
        return False

    background = str(option.get("background_source_url") or "").strip()
    local_background = str(option.get("local_background_path") or "").strip()
    if background.startswith("generated:"):
        caption = str(option.get("caption") or "").casefold()
        return "imagem ilustrativa" in caption or "illustrative image" in caption
    parsed_background = urlparse(background)
    background_url_ok = parsed_background.scheme == "https" and bool(parsed_background.netloc)
    background_file_ok = bool(local_background and Path(local_background).is_file())
    if not (background_url_ok or background_file_ok):
        return False

    credit = option.get("image_credit")
    if not isinstance(credit, dict):
        return False
    required = ("author", "license", "license_url", "source_url")
    if not all(str(credit.get(key) or "").strip() for key in required):
        return False
    caption = str(option.get("caption") or "")
    return all(str(credit[key]) in caption for key in ("author", "license_url", "source_url"))


def _archive_pair_ready(posts, date_str, slot_idx):
    """Keep an intermediate write of the PT draft out of both publication queues."""
    from en_sync import english_copy_complete

    by_id = {entry.get("id"): entry for entry in posts if isinstance(entry, dict)}
    pair = [by_id.get(f"{lang}_{date_str}_{slot_idx}", {}) for lang in ("pt", "en")]
    pt, en = map(_selected_for_publication, pair)
    current_pipeline = any(entry.get("editorial_pipeline_version") for entry in pair)
    if any(entry.get("approval_source") == "automatic" for entry in pair):
        from editorial_approval import translation_fingerprint
        fingerprint = translation_fingerprint(pt, en)
        if not AUTO_APPROVAL_ENABLED or any(entry.get("translation_review_fingerprint") != fingerprint for entry in pair):
            return False
    if not any(item.get("source_news_date_verified") for item in (pt, en)):
        return True  # Legacy and independently authored entries.
    if any(entry.get("status") not in {"approved", "published"} or entry.get("review_action")
           or (entry.get("approval_source") == "automatic" and not AUTO_APPROVAL_ENABLED)
           for entry in pair):
        return False
    return bool(
        pt.get("source_news_date_verified") and en.get("source_news_date_verified")
        and pt.get("source_news_date") and pt["source_news_date"] == en.get("source_news_date")
        and pt.get("article_url")
        and pt.get("article_url") == en.get("article_url")
        and len((pt.get("body") or "").split()) >= 200
        and english_copy_complete(pt) and english_copy_complete(en)
        and all(pt[key + "_en"].strip() == str(en.get(key) or "").strip() == en[key + "_en"].strip()
                for key in ("title", "summary", "body"))
        and pt["caption_narrative_en"].strip() == en["caption_narrative_en"].strip()
        and all(item.get("title") and item.get("caption") for item in (pt, en))
        and all(_cover_artifact_ready(item) if current_pipeline else item.get("image_url")
                for item in (pt, en))
    )


def _persist_publication_revalidation_state(filepath, pending_posts):
    """Persist a deferred reason so the next run can retry deterministically."""
    try:
        path = Path(filepath)
        temporary = path.with_name(path.name + ".revalidation.tmp")
        temporary.write_text(json.dumps(pending_posts, ensure_ascii=False, indent=4), encoding="utf-8")
        os.replace(temporary, path)
    except (OSError, TypeError, ValueError) as exc:
        print(f"[Publicação] Não foi possível guardar o estado de revalidação: {type(exc).__name__}.")


def get_approved_post(lang, slot_idx, date_str, filepath="pending_posts.json"):
    if not os.path.exists(filepath):
        return None, []
    with open(filepath, "r", encoding="utf-8") as f:
        try:
            pending_posts = json.load(f)
        except json.JSONDecodeError:
            return None, []
    target_id = f"{lang}_{date_str}_{slot_idx}"
    for post in pending_posts:
        if not isinstance(post, dict) or post.get("id") != target_id:
            continue
        if post.get("approval_source") == "automatic" and not AUTO_APPROVAL_ENABLED:
            print(f"[{target_id}] Aprovação automática bloqueada pelo kill switch.")
            continue
        # Um post aprovado que ja foi publicado numa rede mas falhou noutra
        # fica com status "published" e sem URL nessa rede: tem de voltar a
        # ser devolvido para a rede em falta voltar a tenta-lo, em vez de
        # cair no caminho da IA, que geraria um post diferente.
        # Regra hibrida: o primeiro retry e imediato, na mesma run
        # (funcoes publish_*). So se as 3 tentativas imediatas falharem e
        # que o post volta a ser devolvido numa run seguinte, para voltar
        # a tentar o feed ou a story em falta, ate ao fim da janela.
        opt = _selected_for_publication(post)
        if not opt:
            continue
        networks = opt.get("networks", ["instagram", "facebook"])
        if not isinstance(networks, list):
            networks = ["instagram", "facebook"]

        status = post.get("status")
        status_ok = False
        if status == "approved":
            status_ok = True
        elif status == "published":
            needs_feed = any(p in networks and not post.get(f"{p}_url") for p in ("instagram", "facebook"))
            needs_story = any(p in networks and not post.get(f"{p}_story_id") for p in ("instagram", "facebook"))
            status_ok = bool(needs_feed or needs_story)
        if status_ok and not post.get("review_action"):
            if status == "approved" and not _archive_pair_ready(pending_posts, date_str, slot_idx):
                print(f"[{target_id}] Preparação PT/EN incompleta. Publicação adiada.")
                return None, pending_posts
            # A reserve edition can sit approved for several days. Recheck the
            # immutable source facts immediately before using it, and require a
            # recent independent timestamp for automatic approvals. Human
            # choices still pass the same factual and image checks, while the
            # stronger freshness requirement remains opt-in for those entries
            # through the reserve flag or environment variable.
            if status == "approved":
                try:
                    from editorial_approval import (
                        publication_revalidation_status,
                        revalidate_option_for_publication,
                    )

                    option_to_check = opt
                    stamp = post.get("publication_revalidated_at") or option_to_check.get("publication_revalidated_at")
                    requires_fresh = (
                        post.get("approval_source") == "automatic"
                        or post.get("publication_revalidation_required") is True
                        or os.getenv("EDITORIAL_REQUIRE_PUBLICATION_REVALIDATION", "false").strip().lower()
                        in {"1", "true", "yes"}
                    )
                    # Preserve the historical hand-authored queue format. It
                    # predates source-evidence fields and is already guarded by
                    # the PT/EN pair checks above. New reserve entries and all
                    # automatic approvals carry the evidence fields and pass
                    # through the stricter gate below.
                    has_revalidation_fields = any(
                        option_to_check.get(field)
                        for field in ("source_date_evidence", "source_headline",
                                      "editorial_source_excerpt", "background_source_url")
                    )
                    if not has_revalidation_fields and not requires_fresh:
                        return post, pending_posts
                    if has_revalidation_fields:
                        # This is deliberately executed at publication time,
                        # even for a manual choice. The approval workflow may
                        # have run days earlier while the entry was in reserve.
                        # Provider errors propagate and leave the post pending.
                        verified, verifier_reason = revalidate_option_for_publication(
                            option_to_check,
                            date.fromisoformat(date_str),
                            _independent_publication_verifier,
                        )
                        if not verified:
                            post["publication_revalidation_status"] = "blocked"
                            post["publication_revalidation_reason"] = verifier_reason
                            _persist_publication_revalidation_state(filepath, pending_posts)
                            print(f"[{target_id}] Revisão independente antes da publicação falhou: {verifier_reason}.")
                            return None, pending_posts
                        stamp = option_to_check.get("publication_revalidated_at") or stamp
                        post["publication_revalidated_at"] = stamp
                        post["publication_revalidation_version"] = option_to_check.get(
                            "publication_revalidation_version"
                        )
                    # The automatic reviewer records the PT decision. Reuse its
                    # stamp for the matching EN pair after synchronization.
                    if not stamp:
                        pt_entry = next((item for item in pending_posts
                                         if item.get("id") == f"pt_{date_str}_{slot_idx}"), None)
                        if isinstance(pt_entry, dict):
                            stamp = pt_entry.get("publication_revalidated_at")
                    ok, reason = publication_revalidation_status(
                        option_to_check,
                        date.fromisoformat(date_str),
                        checked_at=stamp,
                        require_fresh=requires_fresh,
                    )
                    if not ok:
                        post["publication_revalidation_status"] = "blocked"
                        post["publication_revalidation_reason"] = reason
                        _persist_publication_revalidation_state(filepath, pending_posts)
                        print(f"[{target_id}] Revalidação antes da publicação falhou: {reason}.")
                        return None, pending_posts
                    post["publication_revalidation_status"] = "passed"
                    post["publication_revalidation_reason"] = reason
                except Exception as exc:
                    post["publication_revalidation_status"] = "blocked"
                    post["publication_revalidation_reason"] = type(exc).__name__
                    _persist_publication_revalidation_state(filepath, pending_posts)
                    print(f"[{target_id}] Revalidação antes da publicação indisponível: {type(exc).__name__}.")
                    return None, pending_posts
            return post, pending_posts
    return None, pending_posts


def create_image_with_text(
    category_to_draw,
    title_to_draw,
    lang,
    template_path="template.jpg",
    overlay_path="overlay.png",
    output_path="output.jpg",
    description_to_draw="",
    highlight_text="",
    layout_name="auto",
    layout_preference="",
    breaking_candidate=False,
    background_query="",
    manual_background_url="",
    year=None,
    relevance_level=None,
    **kwargs,
):
    result = render_post_image(
        category_to_draw,
        title_to_draw,
        lang,
        template_path=template_path,
        overlay_path=overlay_path,
        output_path=output_path,
        description_to_draw=description_to_draw,
        highlight_text=highlight_text,
        layout_name=layout_name,
        layout_preference=layout_preference,
        breaking_candidate=breaking_candidate,
        background_query=background_query,
        manual_background_url=manual_background_url,
        year=year,
        relevance_level=relevance_level,
        **kwargs,
    )
    print(f"[{lang}] Imagem guardada: {output_path}")
    return result


def publish_to_instagram(image_url, caption, lang):
    """Publica no feed do Instagram. Retry SEMPRE na mesma run, como a story.

    Ate 3 tentativas com 20 s de espera, para qualquer erro (contentor,
    publicacao ou excecao), alem do retry interno do 9007 no media_publish
    (ate 6 vezes com 20 s). Se falhar as 3 tentativas, devolve insucesso e
    se falharem as 3 tentativas, a proxima run volta a tentar, com novas
    tentativas imediatas, ate ao fim da janela.
    """
    token = IG_CREDENTIALS.get(lang, {}).get("token")
    user_id = IG_CREDENTIALS.get(lang, {}).get("user_id")
    if not token or not user_id:
        print(f"[{lang}] Credenciais Instagram nao configuradas.")
        return {"success": False}
    import time as _time
    for _attempt in range(1, 4):
        try:
            res = requests.post(
                f"https://graph.facebook.com/v25.0/{user_id}/media",
                data={"image_url": image_url, "caption": caption, "access_token": token},
                timeout=60,
            )
            res_data = res.json()
            if "id" not in res_data:
                print(f"[{lang}] Instagram feed (tentativa {_attempt}/3): Erro Media Container:", res_data)
            else:
                pub_data = {}
                for _pub_attempt in range(6):
                    pub = requests.post(
                        f"https://graph.facebook.com/v25.0/{user_id}/media_publish",
                        data={"creation_id": res_data["id"], "access_token": token},
                        timeout=60,
                    )
                    pub_data = pub.json()
                    if "id" in pub_data:
                        break
                    err = pub_data.get("error", {}) if isinstance(pub_data, dict) else {}
                    if err.get("code") == 9007 or "not available" in str(err.get("message", "")).lower():
                        print(f"[{lang}] Instagram ainda a processar a imagem, a voltar a tentar publicar...")
                        _time.sleep(20)
                        continue
                    break
                if "id" in pub_data:
                    instagram_id = pub_data["id"]
                    permalink = ""
                    try:
                        details = requests.get(
                            f"https://graph.facebook.com/v25.0/{instagram_id}",
                            params={"fields": "permalink", "access_token": token},
                            timeout=20,
                        )
                        permalink = details.json().get("permalink", "")
                    except Exception as details_exc:
                        print(f"[{lang}] Publicado, mas nao foi possivel obter permalink: {details_exc}")
                    print(f"[{lang}] Publicado! Post ID: {instagram_id}")
                    return {"success": True, "id": instagram_id, "permalink": permalink}
                print(f"[{lang}] Instagram feed (tentativa {_attempt}/3): Erro ao publicar:", pub_data)
        except Exception as e:
            print(f"[{lang}] Instagram feed: resposta incerta ({type(e).__name__}).")
            return {"success": False}
        if _attempt < 3:
            print(f"[{lang}] Instagram feed: a retentar apenas o feed, na mesma run, em 20 s...")
            _time.sleep(20)
    print(f"[{lang}] Instagram feed: falhou apos 3 tentativas na mesma run; sera retentado na proxima run.")
    return {"success": False}


_STORY_9X16_CACHE = {}


def story_image_9x16_url(image_url, lang="pt"):
    """Devolve uma URL 9:16 (1080x1920) da imagem do feed, sem cortar a
    imagem original: a imagem do feed fica inteira, centrada, sobre um
    fundo desfocado da propria imagem. Se a conversao ou o upload
    falharem, devolve a URL original, para a story sair na mesma,
    ainda que cortada, em vez de falhar."""
    if not image_url:
        return image_url
    if image_url in _STORY_9X16_CACHE:
        return _STORY_9X16_CACHE[image_url]
    try:
        import io
        from PIL import Image, ImageFilter, ImageEnhance
        mirror_match = re.search(r"/images/approved/([^/?#]+)$", str(image_url))
        raw_bytes = None
        if mirror_match:
            local_mirror = os.path.join("site", "images", "approved", mirror_match.group(1))
            if os.path.isfile(local_mirror):
                with open(local_mirror, "rb") as lf:
                    raw_bytes = lf.read()
        if raw_bytes is None:
            resp = requests.get(image_url, timeout=30)
            if resp.status_code != 200 or not resp.content:
                return image_url
            raw_bytes = resp.content
        img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        W, H = 1080, 1920
        bg = img.copy()
        scale = max(W / bg.width, H / bg.height)
        bg = bg.resize((int(bg.width * scale + 0.5), int(bg.height * scale + 0.5)), Image.LANCZOS)
        left = (bg.width - W) // 2
        top = (bg.height - H) // 2
        bg = bg.crop((left, top, left + W, top + H))
        bg = bg.filter(ImageFilter.GaussianBlur(20))
        bg = ImageEnhance.Brightness(bg).enhance(0.6)
        canvas = bg
        fg = img.copy()
        scale_fg = min(W / fg.width, H / fg.height)
        fg = fg.resize((int(fg.width * scale_fg + 0.5), int(fg.height * scale_fg + 0.5)), Image.LANCZOS)
        canvas.paste(fg, ((W - fg.width) // 2, (H - fg.height) // 2))
        out_path = f"story_9x16_{lang}.jpg"
        canvas.save(out_path, "JPEG", quality=92)
        api_key = os.environ.get("IMGBB_API_KEY", "")
        if not api_key:
            return image_url
        with open(out_path, "rb") as f:
            res = requests.post(
                "https://api.imgbb.com/1/upload",
                data={"key": api_key},
                files={"image": f},
                timeout=60,
            )
        data = res.json()
        if data.get("success"):
            story_url = data["data"]["url"]
            _STORY_9X16_CACHE[image_url] = story_url
            return story_url
        return image_url
    except Exception as e:
        print(f"Story 9:16: conversao falhou ({e}), a usar a imagem original.")
        return image_url

def publish_instagram_story(image_url, lang):
    """Publica a mesma imagem como Story do Instagram (24h, sem legenda).

    Fluxo Graph API igual ao do feed, mas com media_type=STORIES e sem
    caption (o Instagram ignora legenda em Stories). Retry IMEDIATO, na
    mesma run, ate 3 tentativas com 20 s de espera, para qualquer erro:
    a story sai, em principio, junto ao feed, com retry imediato; so se
    as 3 tentativas imediatas falharem e que vai para a proxima run. Best-effort: devolve o id da story ou False, nunca levanta
    excecao, para uma falha na story nao transformar um post do feed ja
    publicado num falhado.
    """
    image_url = story_image_9x16_url(image_url, lang=lang)
    token = IG_CREDENTIALS.get(lang, {}).get("token")
    user_id = IG_CREDENTIALS.get(lang, {}).get("user_id")
    if not token or not user_id:
        print(f"[{lang}] Story Instagram: credenciais nao configuradas.")
        return False
    import time as _time
    for _attempt in range(1, 4):
        try:
            res = requests.post(
                f"https://graph.facebook.com/v25.0/{user_id}/media",
                data={"image_url": image_url, "media_type": "STORIES", "access_token": token},
                timeout=60,
            )
            res_data = res.json()
            if "id" not in res_data:
                print(f"[{lang}] Story Instagram (tentativa {_attempt}/3): erro no container:", res_data)
            else:
                pub_data = {}
                for _pub_attempt in range(6):
                    pub = requests.post(
                        f"https://graph.facebook.com/v25.0/{user_id}/media_publish",
                        data={"creation_id": res_data["id"], "access_token": token},
                        timeout=60,
                    )
                    pub_data = pub.json()
                    if "id" in pub_data:
                        break
                    err = pub_data.get("error", {}) if isinstance(pub_data, dict) else {}
                    if err.get("code") == 9007 or "not available" in str(err.get("message", "")).lower():
                        print(f"[{lang}] Story Instagram ainda a processar, a voltar a tentar...")
                        _time.sleep(10)
                        continue
                    break
                if "id" in pub_data:
                    print(f"[{lang}] Story Instagram publicada! ID: {pub_data['id']}")
                    return pub_data["id"]
                print(f"[{lang}] Story Instagram (tentativa {_attempt}/3): erro ao publicar:", pub_data)
        except Exception as e:
            print(f"[{lang}] Story Instagram: resposta incerta ({type(e).__name__}).")
            return False
        if _attempt < 3:
            print(f"[{lang}] Story Instagram: a retentar apenas a story, na mesma run, em 20 s...")
            _time.sleep(20)
    print(f"[{lang}] Story Instagram: falhou apos 3 tentativas na mesma run; sera retentada na proxima run.")
    return False

# Atividade dos seguidores por dia da semana, medida nos prints das
# Estatisticas do Instagram (Horas de atividade dos seguidores, 4 nov 2026).
# Valores 0-100 por bloco de 3 h (0h, 3h, 6h, 9h, 12h, 15h, 18h, 21h),
# normalizados pelo pico de cada dia (18h = 100). Segunda=0 ... Domingo=6.
ACTIVITY_BY_WEEKDAY = {
    0: {0: 46, 3: 14, 6: 44, 9: 77, 12: 89, 15: 89, 18: 100, 21: 97},
    1: {0: 37, 3: 11, 6: 45, 9: 70, 12: 89, 15: 91, 18: 100, 21: 95},
    2: {0: 41, 3: 11, 6: 47, 9: 75, 12: 86, 15: 89, 18: 100, 21: 94},
    3: {0: 37, 3: 11, 6: 49, 9: 68, 12: 86, 15: 91, 18: 100, 21: 97},
    4: {0: 37, 3: 11, 6: 46, 9: 69, 12: 91, 15: 92, 18: 100, 21: 99},
    5: {0: 51, 3: 17, 6: 22, 9: 70, 12: 92, 15: 93, 18: 100, 21: 99},
    6: {0: 59, 3: 22, 6: 18, 9: 63, 12: 94, 15: 92, 18: 100, 21: 97},
}


def weighted_target_mins(start_mins, end_mins, weekday):
    """Sorteio do minuto-alvo com pesos da atividade dos seguidores:
    cada minuto pesa a atividade do bloco de 3 h a que pertence
    (medida nas Estatisticas do Instagram), por isso os alvos caem mais
    vezes nas horas de maior afluencia (fim da manha e 18h-21h30).
    O dia da semana (segunda=0 ... domingo=6) usa a tabela propria.
    As janelas nao mudam: manha 08:00-13:30, tarde 17:00-21:30."""
    activity = ACTIVITY_BY_WEEKDAY.get(weekday, ACTIVITY_BY_WEEKDAY[2])
    minutes = list(range(start_mins, end_mins + 1))
    weights = [activity[(m // 180) * 3] for m in minutes]
    return random.choices(minutes, weights=weights)[0]


def _day_targets(state, lang, local_date_str, weekday):
    """Alvos do dia, iguais para todas as linguas (e para Facebook e
    Instagram, que partilham o alvo da lingua): copia os de outra lingua
    quando ja existirem para hoje; senao sorteia com os pesos da atividade
    dos seguidores desse dia da semana."""
    for other_lang, other_state in state.items():
        if other_lang != lang and isinstance(other_state, dict) and other_state.get("date") == local_date_str:
            if "morning_target_time" in other_state and "evening_target_time" in other_state:
                return other_state["morning_target_time"], other_state["evening_target_time"]
    m = weighted_target_mins(8 * 60, 13 * 60 + 30, weekday)
    e = weighted_target_mins(17 * 60, 21 * 60 + 30, weekday)
    return f"{m // 60:02d}:{m % 60:02d}", f"{e // 60:02d}:{e % 60:02d}"


def _reconcile_feed(platform, lang, caption):
    """Look for the exact caption after an interrupted publication."""
    if not caption:
        return None
    if platform == "facebook":
        cfg = BUFFER_CHANNELS.get(lang) or {}
        page_id = os.environ.get("FB_PAGE_ID" if lang == "pt" else "FB_PAGE_ID_EN", "") or cfg.get("page_id")
        token = os.environ.get(cfg.get("page_token_env", ""), "")
        found = _find_facebook_post_by_message(page_id, token, caption, attempts=1) if page_id and token else None
        return dict(found, success=True) if found else None
    credentials = IG_CREDENTIALS.get(lang) or {}
    if not credentials.get("token") or not credentials.get("user_id"):
        return None
    try:
        response = requests.get(f"https://graph.facebook.com/v25.0/{credentials['user_id']}/media",
                                params={"fields": "id,caption,permalink", "limit": 50,
                                        "access_token": credentials["token"]}, timeout=30)
        response.raise_for_status()
        for item in response.json().get("data", []):
            if normalize_text(item.get("caption", "")) == normalize_text(caption):
                return {"success": True, "id": item["id"], "permalink": item.get("permalink", "")}
    except (requests.RequestException, ValueError, KeyError):
        return None
    return None


def _guarded_social_action(day, slot, lang, platform, kind, image, send, caption=""):
    import hashlib
    from publication_ledger import guarded_publish

    key = f"{day}/{slot}/{lang}/{platform}/{kind}"
    revision = hashlib.sha256(f"{image}\n{caption}".encode()).hexdigest()
    return guarded_publish(key, revision, send,
                           lambda: _reconcile_feed(platform, lang, caption) if kind == "feed" else None,
                           lambda result: bool(result.get("success")) if isinstance(result, dict) else bool(result))


def main():
    state = load_publish_state()

    target_slot_env = os.environ.get("TARGET_SLOT", "auto").strip().lower()
    force_publish = os.environ.get("FORCE_PUBLISH", "false").strip().lower() in ("true", "1", "yes")

    enable_en_publish = os.environ.get("ENABLE_EN_PUBLISH", "false").strip().lower() in ("true", "1", "yes")
    langs = ["pt"] + (["en"] if enable_en_publish else [])
    for lang in langs:
        tz_name = "Europe/Lisbon"
        tz = ZoneInfo(tz_name)
        local_now = datetime.now(tz)
        local_mins = local_now.hour * 60 + local_now.minute
        local_time_str = f"{local_now.hour:02d}:{local_now.minute:02d}"
        local_date_str = local_now.strftime("%Y-%m-%d")

        # Reset ou inicializacao de estado diario
        lang_state = state.setdefault(lang, {})
        new_day = lang_state.get("date") != local_date_str
        if new_day:
            lang_state.clear()
            # Alvos do dia, iguais para PT e EN: sorteio com os pesos da
            # atividade dos seguidores (ou copia dos da outra lingua, se ja
            # existirem para hoje). Janela 1: 08:00 a 13:30; Janela 2: 17:00 a 21:30.
            m_target_str, e_target_str = _day_targets(state, lang, local_date_str, local_now.weekday())

            lang_state.update({
                "date": local_date_str,
                "morning_target_time": m_target_str,
                "evening_target_time": e_target_str,
                "instagram": {"morning_posted": False, "evening_posted": False, "morning_attempted": False, "evening_attempted": False, "morning_story_posted": False, "evening_story_posted": False, "last_post_time": None},
                "facebook": {"morning_posted": False, "evening_posted": False, "morning_attempted": False, "evening_attempted": False, "morning_story_posted": False, "evening_story_posted": False, "last_post_time": None},
            })
            save_publish_state(state)
        else:
            # Garante que existem os alvos sorteados se o estado foi criado anteriormente sem eles
            state_updated = False
            if "morning_target_time" not in lang_state or "evening_target_time" not in lang_state:
                m_target_str, e_target_str = _day_targets(state, lang, local_date_str, local_now.weekday())
                if "morning_target_time" not in lang_state:
                    lang_state["morning_target_time"] = m_target_str
                if "evening_target_time" not in lang_state:
                    lang_state["evening_target_time"] = e_target_str
                state_updated = True
            if state_updated:
                save_publish_state(state)

        morning_target = lang_state.get("morning_target_time", "10:30")
        evening_target = lang_state.get("evening_target_time", "19:00")

        if not force_publish and not is_within_posting_hours(lang):
            print(f"[{lang}] Fora dos intervalos permitidos (08:00-14:30 ou 17:00-22:30 de Portugal Continental, janelas com 60 min de tolerancia). Hora atual: {local_time_str}. A saltar.")
            continue

        # Avaliar se cada janela esta pronta para publicar com base no horario sorteado
        # Janela 1: 08:00 a 13:30, mais 60 min de tolerancia (ate 14:30) para a ultima run atrasada
        in_morning_window = 8 * 60 <= local_mins <= 14 * 60 + 30
        # Ultimos 10 min da janela (>= 13:20) forcam publicacao se ainda nao tiver saido
        morning_ready = (
            force_publish
            or target_slot_env in ("1", "morning")
            or (in_morning_window and (local_time_str >= morning_target or local_mins >= 13 * 60 + 20))
        )

        # Janela 2: 17:00 a 21:30, mais 60 min de tolerancia (ate 22:30) para a ultima run atrasada
        in_evening_window = 17 * 60 <= local_mins <= 22 * 60 + 30
        # Ultimos 10 min da janela (>= 21:20) forcam publicacao se ainda nao tiver saido
        evening_ready = (
            force_publish
            or target_slot_env in ("2", "evening")
            or (in_evening_window and (local_time_str >= evening_target or local_mins >= 21 * 60 + 20))
        )

        # Facebook vai pelo Buffer (posts publicos no feed). Sem chave, o
        # Facebook fica de fora do ciclo e nao sai um post direto privado.
        buffer_api_key = os.environ.get("BUFFER_API_KEY", "").strip()
        if buffer_api_key:
            target_platforms = ("instagram", "facebook")
        else:
            print(f"[{lang}] Facebook: sem BUFFER_API_KEY, so Instagram neste ciclo.")
            target_platforms = ("instagram",)

        platforms_to_post = []
        for pname in target_platforms:
            pstate = lang_state.get(pname, {})
            morning_pending = not pstate.get("morning_posted", False) or not pstate.get("morning_story_posted", False)
            evening_pending = not pstate.get("evening_posted", False) or not pstate.get("evening_story_posted", False)

            if target_slot_env in ("1", "morning"):
                if morning_pending or force_publish:
                    platforms_to_post.append((pname, "morning", 1))
            elif target_slot_env in ("2", "evening"):
                if evening_pending or force_publish:
                    platforms_to_post.append((pname, "evening", 2))
            else:
                # Modo automatico por janela e horario sorteado
                if in_morning_window and morning_pending:
                    if morning_ready:
                        platforms_to_post.append((pname, "morning", 1))
                    else:
                        print(f"[{lang}] {pname}: Janela da Manha ativa, horario sorteado para hoje e {morning_target} (hora atual: {local_time_str}). Aguardando.")
                elif in_evening_window and evening_pending:
                    if evening_ready:
                        platforms_to_post.append((pname, "evening", 2))
                    else:
                        print(f"[{lang}] {pname}: Janela da Tarde ativa, horario sorteado para hoje e {evening_target} (hora atual: {local_time_str}). Aguardando.")
                elif force_publish:
                    if morning_pending:
                        platforms_to_post.append((pname, "morning", 1))
                    elif evening_pending:
                        platforms_to_post.append((pname, "evening", 2))

        if not platforms_to_post:
            print(f"[{lang}] Nenhuma rede com publicacao a executar agora (hora de Lisboa: {local_time_str}).")
            continue

        print(f"[{lang}] Plataformas a publicar agora: {[p[0] for p in platforms_to_post]}")

        output_image_path = f"post_{lang}.jpg"
        historical_news_of_chosen_day = []
        used_approved_post = False
        approved_entry = None
        pending_posts = []
        option = None
        networks = ["instagram"]
        caption_instagram = ""
        caption_facebook = ""
        category = "ATUALIDADE"
        short_title = ""
        overlay_description = ""
        breaking_candidate = False

        # Try to get an approved post for the first available platform slot
        approved_entry_found = False
        for pname, pslot, pidx in platforms_to_post:
            approved_entry, pending_posts = get_approved_post(lang, pidx, local_date_str)
            if approved_entry:
                approved_entry_found = True
                option = None
                sel_idx = approved_entry.get("selected_option", 0)
                options = approved_entry.get("options", [])
                if options and sel_idx < len(options):
                    option = options[sel_idx]
                    networks = option.get("networks", ["instagram"])
                    if not isinstance(networks, list):
                        networks = ["instagram"]
                    caption_instagram = normalize_text(option.get("caption_instagram", "") or option.get("caption", ""))
                    caption_facebook = normalize_text(option.get("caption_facebook", "") or option.get("caption", ""))
                    year = option.get("year")
                    # Post aprovado ja traz tudo (legenda, titulo, ano, imagem):

                    category = normalize_text(option.get("category", "ATUALIDADE" if lang == "pt" else "NEWS"), uppercase=True)
                    short_title = normalize_text(option.get("title", ""))
                    overlay_description = normalize_text(option.get("overlay_description", ""))
                    breaking_candidate = bool(option.get("breaking_candidate", False))

                    layout_override = str(approved_entry.get("layout_override", "")).strip().lower().replace("-", "_")
                    theme_suggestion = normalize_text(approved_entry.get("theme_suggestion", ""))
                    manual_background_url = normalize_text(approved_entry.get("manual_background_url", ""))
                    needs_rerender = bool(layout_override or theme_suggestion or manual_background_url or not option.get("image_url"))

                    if needs_rerender:
                        try:
                            render_details = create_image_with_text(
                                category,
                                short_title,
                                lang,
                                output_path=output_image_path,
                                description_to_draw=overlay_description,
                                highlight_text=normalize_text(option.get("highlight_text", "")),
                                layout_name=layout_override or "auto",
                                layout_preference=option.get("layout_preference", "template_1"),
                                breaking_candidate=breaking_candidate,
                                background_query=normalize_text(theme_suggestion or option.get("image_theme", "") or option.get("title", "")),
                                manual_background_url=manual_background_url,
                                year=year,
                                relevance_level=(option.get("relevance") or {}).get("level"),
                                return_details=True,
                            )
                            # Garantia de fundo unico: quando ha um fundo
                            # manual (a foto aprovada), o render tem de o
                            # ter usado. Se o download falhou e a pesquisa
                            # automatica devolveu outra foto, recusar o
                            # render — o fallback abaixo usa a preview
                            # aprovada (PT) ou aborta o slot (EN), mas o
                            # post nunca sai com uma foto diferente da
                            # aprovada. Sem isto, um timeout do ImgBB
                            # trocava a foto em silencio (4 nov 2026,
                            # manha e tarde). Reaplicada a 5 nov 2026 apos
                            # o commit fab6e14 a ter revertido (push local
                            # sem sincronizar com a main).
                            if manual_background_url:
                                used_bg = str((render_details or {}).get("background_source_url", "") or "").strip()
                                if used_bg != manual_background_url.strip():
                                    raise RuntimeError(
                                        "fundo manual falhou; pesquisa automatica recusada "
                                        f"(manual: {manual_background_url[:100]}, usado: {used_bg[:100]})"
                                    )
                            used_approved_post = True
                        except Exception as e:
                            print(f"[{lang}] Erro ao re-renderizar post aprovado: {e}.")
                            img_url = option.get("image_url")
                            if img_url:
                                try:
                                    if copy_image_reference_to_path(img_url, output_image_path):
                                        used_approved_post = True
                                        print(f"[{lang}] Fallback para preview ja aprovada apos falha de re-render.")
                                except Exception as fallback_exc:
                                    print(f"[{lang}] Tambem falhou o fallback da preview aprovada: {fallback_exc}.")
                    else:
                        img_url = option.get("image_url")
                        try:
                            if copy_image_reference_to_path(img_url, output_image_path):
                                used_approved_post = True
                        except Exception as e:
                            print(f"[{lang}] Erro ao descarregar a imagem pré-aprovada: {e}.")
                break

        if approved_entry_found and not used_approved_post:
            # Post aprovado existe mas a imagem nao ficou pronta (download
            # da preview falhou ou re-render falhou): abortar em vez de cair
            # no caminho da IA, que publicaria um post diferente do aprovado.
            print(f"[{lang}] ERRO: post aprovado sem imagem utilizavel. A abortar publicacao (sem fallback para IA).")
            continue

        if not used_approved_post:
            # Sem post aprovado utilizavel para este slot: abortar sem
            # fallback para IA. A aprovacao manual e obrigatoria.
            print(f"[{lang}] ERRO: sem post aprovado utilizavel para este slot. A abortar sem fallback para IA (sem listagem de candidatos).")
            continue

        # Obter URL publica da imagem (reutiliza se ja disponivel, senao faz upload)
        imgbb_api_key = os.environ.get("IMGBB_API_KEY")
        public_image_url = None
        delete_url = ""

        existing_img_url = option.get("image_url", "") if option else ""
        if not needs_rerender and existing_img_url and str(existing_img_url).startswith("http"):
            public_image_url = existing_img_url
            delete_url = option.get("image_delete_url", "")
            print(f"[{lang}] A reutilizar URL publica da imagem aprovada: {public_image_url}")
            # Garantia de preview atual: o Instagram vai buscar a imagem
            # ao URL do site no instante da publicacao. Se a preview foi
            # enviada para o repo segundos antes desta run, o deploy do
            # Pages ainda nao propagou (ou o CDN ainda serve a versao
            # antiga) e o post sai com a imagem anterior — 5 nov 2026,
            # 19:10, o EN da tarde saiu com o template_3 antigo apesar
            # de a preview nova (template_2, "UK COURT" em ciano) ja
            # estar no repo. Nesse caso, subir o ficheiro local (a
            # verdade do repo) para o ImgBB e entregar ao Instagram
            # essa URL imutavel; se o upload falhar, manter o URL do
            # site (comportamento anterior). A story usa o mesmo
            # public_image_url, por isso fica coberta tambem.
            if site_preview_matches_repo(public_image_url) is False:
                print(f"[{lang}] Site ainda serve versao antiga da preview; a subir o ficheiro local para o ImgBB.")
                if imgbb_api_key:
                    _m = re.search(r"/images/approved/([^/?#]+)$", str(public_image_url))
                    _local = os.path.join("site", "images", "approved", _m.group(1)) if _m else ""
                    try:
                        with open(_local, "rb") as img_file:
                            imgbb_res = requests.post(
                                "https://api.imgbb.com/1/upload",
                                data={"key": imgbb_api_key},
                                files={"image": img_file},
                                timeout=60,
                            )
                        imgbb_data = imgbb_res.json()
                        if imgbb_data.get("success"):
                            public_image_url = imgbb_data["data"]["url"]
                            delete_url = imgbb_data["data"].get("delete_url", "")
                            print(f"[{lang}] Preview atualizada via ImgBB: {public_image_url}")
                        else:
                            print(f"[{lang}] Erro IMGBB na preview atualizada: {imgbb_data}")
                    except Exception as e:
                        print(f"[{lang}] Excecao IMGBB na preview atualizada: {e}")
                else:
                    print(f"[{lang}] IMGBB_API_KEY nao configurado; a manter o URL do site.")
        else:
            if not os.path.exists(output_image_path):
                print(f"[{lang}] Imagem nao encontrada em {output_image_path}. A saltar todas as redes.")
                continue

            if imgbb_api_key:
                try:
                    with open(output_image_path, "rb") as img_file:
                        imgbb_res = requests.post(
                            "https://api.imgbb.com/1/upload",
                            data={"key": imgbb_api_key},
                            files={"image": img_file},
                            timeout=60,
                        )
                    imgbb_data = imgbb_res.json()
                    if imgbb_data.get("success"):
                        upload_data = imgbb_data.get("data", {})
                        public_image_url = upload_data["url"]
                        delete_url = upload_data.get("delete_url", "")
                        if option is not None:
                            option["image_url"] = public_image_url
                            option["image_delete_url"] = delete_url
                            with open("pending_posts.json", "w", encoding="utf-8") as pf:
                                json.dump(pending_posts, pf, ensure_ascii=False, indent=4)
                    else:
                        print(f"[{lang}] Erro IMGBB: {imgbb_data}")
                except Exception as e:
                    print(f"[{lang}] Excecao IMGBB: {e}")
            else:
                print(f"[{lang}] IMGBB_API_KEY nao configurado. Imagem guardada localmente.")

            if not public_image_url and existing_img_url and str(existing_img_url).startswith("http"):
                public_image_url = existing_img_url
                delete_url = option.get("image_delete_url", "")
                print(f"[{lang}] Fallback para URL publica existente da preview: {public_image_url}")

        if not public_image_url:
            print(f"[{lang}] Nao foi possivel obter URL publica da imagem. A saltar todas as redes.")
            continue

        # Publish to each platform that has a window now and is in the post's networks
        for pname, pslot, pidx in platforms_to_post:
            if pname not in networks:
                print(f"[{lang}] {pname}: Nao esta nas networks desta noticia ({networks}).")
                continue

            pstate = lang_state[pname]
            feed_done = bool(approved_entry and approved_entry.get(f"{pname}_url")) or bool(pstate.get(f"{pslot}_posted", False))
            story_done = bool(approved_entry and approved_entry.get(f"{pname}_story_id")) or bool(pstate.get(f"{pslot}_story_posted", False))

            if feed_done and story_done:
                continue

            if feed_done and not story_done:
                # Fallback apos as 3 tentativas imediatas falharem na run
                # anterior: retenta apenas a story, sem republicar o feed.
                # A funcao da story faz, ela propria, 3 tentativas imediatas.
                story_result = False
                if pname == "instagram":
                    story_result = _guarded_social_action(local_date_str, pslot, lang, pname, "story", public_image_url,
                        lambda: publish_instagram_story(public_image_url, lang))
                elif pname == "facebook":
                    story_result = _guarded_social_action(local_date_str, pslot, lang, pname, "story", public_image_url,
                        lambda: publish_facebook_story(public_image_url, lang))
                if story_result:
                    if approved_entry:
                        approved_entry[f"{pname}_story_id"] = str(story_result)
                        if pname == "instagram" and "facebook" not in target_platforms and os.environ.get("META_CROSSPOST_ENABLED", "").strip().lower() in ("true", "1", "yes"):
                            approved_entry["facebook_story_id"] = f"crosspost_story_{story_result}"
                            lang_state.get("facebook", {})[f"{pslot}_story_posted"] = True
                        with open("pending_posts.json", "w", encoding="utf-8") as pf:
                            json.dump(pending_posts, pf, ensure_ascii=False, indent=4)
                    pstate[f"{pslot}_story_posted"] = True
                    save_publish_state(state)
                    print(f"[{lang}] {pname}: Story concluida ({story_result}) na proxima run (feed nao republicado).")
                else:
                    print(f"[{lang}] {pname}: Story continua a falhar apos as tentativas imediatas; sera retentada na proxima run, ate ao fim da janela.")
                continue

            # Select platform-specific caption
            if pname == "instagram":
                final_caption = caption_instagram or short_title
            elif pname == "facebook":
                final_caption = caption_facebook or short_title
            final_caption = replace_social_cta(final_caption, platform=pname, lang=lang)
            final_caption = normalize_text(final_caption)

            # Publish to the platform
            publish_success = False
            publish_result = {}

            if pname == "instagram":
                publish_result = _guarded_social_action(local_date_str, pslot, lang, pname, "feed", public_image_url,
                    lambda: publish_to_instagram(public_image_url, final_caption, lang), final_caption)
                publish_success = bool(publish_result.get("success")) if isinstance(publish_result, dict) else bool(publish_result)
            elif pname == "facebook":
                publish_result = _guarded_social_action(local_date_str, pslot, lang, pname, "feed", public_image_url,
                    lambda: publish_to_buffer(final_caption, public_image_url, lang), final_caption)
                publish_success = publish_result is not None

            if publish_success:
                post_id_str = publish_result.get("id", "") if isinstance(publish_result, dict) else ""
                post_url_str = publish_result.get("permalink", "") if isinstance(publish_result, dict) else str(publish_result) if publish_result else ""

                register_imgbb_upload({
                    "kind": "published_post",
                    "lang": lang,
                    "date": local_date_str,
                    "slot": pslot,
                    "platform": pname,
                    "post_id": approved_entry.get("id", "") if approved_entry else "",
                    "image_url": public_image_url,
                    "delete_url": delete_url,
                    "platform_post_id": post_id_str,
                    "platform_post_url": post_url_str,
                    "published_at": datetime.now().isoformat(),
                })

                # The queue is a working file and may be pruned later.  Keep
                # the selected source/display metadata in the append-only
                # history immediately after the feed confirms success.
                persist_published_history_record(
                    approved_entry, option,
                    lang=lang, edition_date=local_date_str, slot=pslot,
                    platform=pname, result=publish_result,
                )

                mark_items_as_published(lang, historical_news_of_chosen_day)

                if approved_entry:
                    approved_entry["status"] = "published"
                    approved_entry[f"{pname}_id"] = post_id_str
                    approved_entry[f"{pname}_url"] = post_url_str
                    approved_entry["published_at"] = datetime.now().isoformat()
                    with open("pending_posts.json", "w", encoding="utf-8") as pf:
                        json.dump(pending_posts, pf, ensure_ascii=False, indent=4)

                # Story da mesma imagem, best-effort: uma falha aqui nao
                # desfaz o post do feed nem impede a run de continuar.
                # O retry da story e imediato, dentro de publish_*_story,
                # na mesma run em primeiro lugar; so se as 3 falharem e que vai para a proxima run, para a story nao
                # sair desfasada do feed.
                story_result = False
                if approved_entry and not approved_entry.get(f"{pname}_story_id"):
                    if pname == "instagram":
                        story_result = _guarded_social_action(local_date_str, pslot, lang, pname, "story", public_image_url,
                            lambda: publish_instagram_story(public_image_url, lang))
                    elif pname == "facebook":
                        story_result = _guarded_social_action(local_date_str, pslot, lang, pname, "story", public_image_url,
                            lambda: publish_facebook_story(public_image_url, lang))
                    if story_result:
                        approved_entry[f"{pname}_story_id"] = str(story_result)
                        with open("pending_posts.json", "w", encoding="utf-8") as pf:
                            json.dump(pending_posts, pf, ensure_ascii=False, indent=4)
                    else:
                        print(f"[{lang}] {pname}: Story falhou apos as tentativas imediatas; sera retentada na proxima run.")

                # Update per-platform state
                pstate = lang_state[pname]
                pstate[f"{pslot}_posted"] = True
                pstate[f"{pslot}_attempted"] = True
                if story_result:
                    # Story feita: a plataforma deixa de estar pendente por causa da story.
                    pstate[f"{pslot}_story_posted"] = True
                pstate["last_post_time"] = local_now.isoformat()

                if pname == "instagram" and "facebook" not in target_platforms and os.environ.get("META_CROSSPOST_ENABLED", "").strip().lower() in ("true", "1", "yes"):
                    # Meta Cross-posting automatico alimenta a Pagina de Facebook (apenas quando ativo)
                    fb_state = lang_state.get("facebook", {})
                    fb_state[f"{pslot}_posted"] = True
                    fb_state[f"{pslot}_attempted"] = True
                    if story_result:
                        fb_state[f"{pslot}_story_posted"] = True
                    fb_state["last_post_time"] = local_now.isoformat()
                    if approved_entry:
                        approved_entry["facebook_id"] = f"crosspost_{post_id_str}"
                        approved_entry["facebook_url"] = (
                            "https://www.facebook.com/profile.php?id=1318455601360516"
                            if lang == "en"
                            else "https://www.facebook.com/noticiasdeontempt"
                        )
                        if story_result:
                            approved_entry["facebook_story_id"] = f"crosspost_story_{story_result}"
                        with open("pending_posts.json", "w", encoding="utf-8") as pf:
                            json.dump(pending_posts, pf, ensure_ascii=False, indent=4)
                    print(f"[{lang}] Facebook: Publicacao e Story geridas automaticamente via Cross-Posting da Meta (Instagram para Facebook).")

                save_publish_state(state)

                print(f"[{lang}] {pname}: Publicado com sucesso!")
            else:
                # Feed falhou apos as 3 tentativas imediatas na mesma run:
                # regista a tentativa, mas a plataforma continua pendente,
                # para a proxima run voltar a tentar, com novas tentativas
                # imediatas, ate ao fim da janela.
                pstate = lang_state[pname]
                pstate[f"{pslot}_attempted"] = True
                save_publish_state(state)
                if approved_entry:
                    approved_entry[f"{pname}_attempted"] = True
                    with open("pending_posts.json", "w", encoding="utf-8") as pf:
                        json.dump(pending_posts, pf, ensure_ascii=False, indent=4)
                print(f"[{lang}] {pname}: Falha na publicacao apos tentativas imediatas; sera retentado na proxima run.")


def publish_to_facebook(message, image_url, backdated_time=None):
    """Publica uma foto como publicacao genuina no Feed (Timeline de Publicacoes) da Pagina do Facebook.
    Requer FB_PAGE_ID + FB_PAGE_ACCESS_TOKEN.
    NOTA (2026-11-02): o ciclo diario ja nao usa esta funcao â€” o feed vai pelo
    Buffer (publish_to_buffer), porque os posts diretos via Graph API, com a
    app em modo Development, ficam so na aba Fotos e nao aparecem no feed.
    Mantem-se aqui para uso manual pontual.
    Suporta opcionalmente backdated_time (timestamp Unix ou string ISO) para publicacoes com data retroativa.

    Usa o fluxo oficial da Meta para publicacoes com imagem no feed:
    1. Upload da foto em modo staged/nao publicado (published=false) para obter photo_id;
    2. POST /{page-id}/feed com attached_media=[{"media_fbid": photo_id}] e message=caption,
       garantindo que o post aparece na aba 'Publicacoes' (Timeline do Feed) e nao apenas em 'Fotos';
    3. Fallback para /{page-id}/photos com published=true se o feed falhar.
    """
    page_id = os.environ.get("FB_PAGE_ID", "")
    page_token = os.environ.get("FB_PAGE_ACCESS_TOKEN", "")
    if not page_id or not page_token:
        print("Credenciais Facebook nao configuradas.")
        return None
    import json as _json
    import requests as _r
    import time as _time
    for _attempt in range(1, 4):
        try:
            # Passo 1: Upload nao publicado da foto para a staging area da pagina
            up = _r.post(
                f"https://graph.facebook.com/v25.0/{page_id}/photos",
                data={"url": image_url, "published": "false", "access_token": page_token},
                timeout=60,
            )
            up_data = up.json()
            photo_id = up_data.get("id")

            if photo_id:
                # Passo 2: Publicar no Feed (Timeline de Publicacoes) com a foto anexada
                _time.sleep(2)
                feed_payload = {
                    "message": message,
                    "attached_media": _json.dumps([{"media_fbid": str(photo_id)}]),
                    "access_token": page_token,
                }
                if backdated_time:
                    feed_payload["backdated_time"] = int(backdated_time) if isinstance(backdated_time, (int, float)) else str(backdated_time)

                feed_res = _r.post(
                    f"https://graph.facebook.com/v25.0/{page_id}/feed",
                    data=feed_payload,
                    timeout=60,
                )
                feed_data = feed_res.json()
                post_id = feed_data.get("id")
                if post_id:
                    print(f"Facebook feed: publicado com sucesso no Feed de Publicacoes! ID: {post_id}")
                    return {"success": True, "id": str(post_id), "permalink": f"https://www.facebook.com/{post_id}"}
                print(f"Facebook feed (tentativa {_attempt}/3): Erro ao anexar foto no feed ({feed_data}), a tentar fallback...")

            # Fallback (Passo 3): POST direto em /photos com published=true explicito
            photo_payload = {"url": image_url, "caption": message, "published": "true", "access_token": page_token}
            if backdated_time:
                photo_payload["backdated_time"] = int(backdated_time) if isinstance(backdated_time, (int, float)) else str(backdated_time)

            res = _r.post(
                f"https://graph.facebook.com/v25.0/{page_id}/photos",
                data=photo_payload,
                timeout=60,
            )
            data = res.json()
            post_id = data.get("post_id") or data.get("id")
            if post_id:
                print(f"Facebook feed: publicado via /photos com published=true! ID: {post_id}")
                return {"success": True, "id": str(post_id), "permalink": f"https://www.facebook.com/{post_id}"}
            print(f"Facebook feed (tentativa {_attempt}/3): Erro:", data)
        except Exception as exc:
            print(f"Facebook feed (tentativa {_attempt}/3): Excecao:", exc)
        if _attempt < 3:
            print("Facebook feed: a retentar apenas o feed, na mesma run, em 20 s...")
            _time.sleep(20)
    print("Facebook feed: falhou apos 3 tentativas na mesma run; sera retentado na proxima run.")
    return None

# Canais do Buffer por lingua (confirmados a 2026-11-02): a chave e o segredo
# BUFFER_API_KEY; os IDs dos canais podem vir das variaveis de ambiente
# BUFFER_CHANNEL_ID_PT / BUFFER_CHANNEL_ID_EN.
BUFFER_CHANNELS = {
    "pt": {
        "channel_id": "6ae8e746e29c69a1713d9390",
        "page_id": "1030669413467151",
        "page_token_env": "FB_PAGE_ACCESS_TOKEN",
        "fallback_permalink": "https://www.facebook.com/noticiasdeontempt",
    },
    "en": {
        "channel_id": "6ae8e746e29c69a1713d938f",
        "page_id": "1318455601360516",
        "page_token_env": "FB_PAGE_ACCESS_TOKEN_EN",
        "fallback_permalink": "https://www.facebook.com/profile.php?id=1318455601360516",
    },
}


def _find_facebook_post_by_message(page_id, page_token, caption, attempts=3):
    """Procura no feed da Pagina o post com esta legenda (para guardar o ID
    real do Facebook depois de publicar via Buffer). Devolve
    {"id": ..., "permalink": ...} ou None."""
    import time as _time

    import requests as _r

    snippet = (caption or "")[:120]
    _time.sleep(5)
    for _attempt in range(1, attempts + 1):
        try:
            res = _r.get(
                f"https://graph.facebook.com/v25.0/{page_id}/posts",
                params={"fields": "id,permalink_url,created_time,message", "limit": 5, "access_token": page_token},
                timeout=30,
            )
            for post in (res.json().get("data") or []):
                msg = post.get("message") or ""
                if msg and (msg == caption or msg.startswith(snippet)):
                    return {"id": str(post["id"]), "permalink": post.get("permalink_url") or f"https://www.facebook.com/{post['id']}"}
        except Exception as exc:
            print(f"Facebook (Buffer): procura do post no feed (tentativa {_attempt}/{attempts}):", exc)
        if _attempt < attempts:
            _time.sleep(10)
    return None


def publish_to_buffer(message, image_url, lang):
    """Publica a imagem com legenda no feed da Pagina do Facebook via Buffer
    (API GraphQL em https://api.buffer.com, Bearer BUFFER_API_KEY).
    O Buffer publica como a propria Pagina, por isso o post aparece publico
    no feed â€” ao contrario do post direto via Graph API em modo Development,
    que fica so na aba Fotos. Devolve {"success": True, "id": <id do post no
    Facebook>, "permalink": ...} ou None apos 3 tentativas. A story do
    Facebook continua pelo caminho direto (publish_facebook_story)."""
    import time as _time

    import requests as _r

    api_key = os.environ.get("BUFFER_API_KEY", "").strip()
    cfg = BUFFER_CHANNELS.get(lang)
    if not cfg:
        print(f"Facebook (Buffer): lingua desconhecida '{lang}'; a abortar para evitar publicar no canal errado.")
        return None
    channel_id = os.environ.get(f"BUFFER_CHANNEL_ID_{lang.upper()}", "").strip() or cfg["channel_id"]
    page_id = os.environ.get("FB_PAGE_ID" if lang == "pt" else "FB_PAGE_ID_EN", "").strip() or cfg["page_id"]
    page_token = os.environ.get(cfg["page_token_env"], "").strip()
    fallback_permalink = cfg.get("fallback_permalink") or f"https://www.facebook.com/{page_id}"
    if not api_key or not channel_id:
        print(f"[{lang}] Facebook (Buffer): BUFFER_API_KEY ou canal nao configurado.")
        return None

    mutation = """
    mutation CreatePost($input: CreatePostInput!) {
      createPost(input: $input) {
        ... on PostActionSuccess { post { id text status createdAt } }
        ... on MutationError { message }
      }
    }
    """
    variables = {
        "input": {
            "text": message,
            "channelId": channel_id,
            "schedulingType": "automatic",
            "mode": "shareNow",
            "assets": [{"image": {"url": image_url}}],
            "metadata": {"facebook": {"type": "post"}},
        }
    }
    for _attempt in range(1, 4):
        try:
            res = _r.post(
                "https://api.buffer.com",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"query": mutation, "variables": variables},
                timeout=60,
            )
            data = res.json()
            created = ((data.get("data") or {}).get("createPost") or {}).get("post") or {}
            buffer_post_id = created.get("id")
            if buffer_post_id:
                print(f"[{lang}] Facebook (Buffer): publicado! Post Buffer: {buffer_post_id}")
                # Ir buscar o ID real do post no Facebook para guardar na entrada.
                found = _find_facebook_post_by_message(page_id, page_token, message) if page_token else None
                if found:
                    print(f"[{lang}] Facebook (Buffer): post no feed: {found['id']}")
                    return {"success": True, "id": found["id"], "permalink": found["permalink"]}
                print(f"[{lang}] Facebook (Buffer): post publicado, a guardar o ID do Buffer ({buffer_post_id}).")
                return {"success": True, "id": str(buffer_post_id), "permalink": fallback_permalink}
            print(f"[{lang}] Facebook (Buffer) (tentativa {_attempt}/3): Erro:", data)
            # O Buffer rejeita um post identico ao que ja publicou ha pouco
            # ("already got this one scheduled or posted"): se o post ja
            # estiver no Buffer/feed, trata-se de sucesso e evita loop infinito.
            _msg_parts = []
            _cp = (data.get("data") or {}).get("createPost") or {}
            if isinstance(_cp, dict) and _cp.get("message"):
                _msg_parts.append(str(_cp["message"]))
            for _err in (data.get("errors") or []):
                if isinstance(_err, dict) and _err.get("message"):
                    _msg_parts.append(str(_err["message"]))
            _msg = " ".join(_msg_parts)
            if "already got this one" in _msg.lower():
                found = _find_facebook_post_by_message(page_id, page_token, message) if page_token else None
                if found:
                    print(f"[{lang}] Facebook (Buffer): o post ja existia no feed: {found['id']}")
                    return {"success": True, "id": found["id"], "permalink": found["permalink"]}
                print(f"[{lang}] Facebook (Buffer): o Buffer confirma que o post ja foi agendado/publicado; a marcar como concluido.")
                return {"success": True, "id": "buffer_duplicate_ok", "permalink": fallback_permalink}
        except Exception as exc:
            print(f"[{lang}] Facebook (Buffer): resposta incerta ({type(exc).__name__}).")
            return None
        if _attempt < 3:
            print(f"[{lang}] Facebook (Buffer): a retentar apenas o feed, na mesma run, em 20 s...")
            _time.sleep(20)
    print(f"[{lang}] Facebook (Buffer): falhou apos 3 tentativas na mesma run; sera retentado na proxima run.")
    return None


def publish_facebook_story(image_url, lang="pt"):
    """Publica a mesma imagem como Story da Pagina do Facebook (24h).

    Dois passos Graph API: primeiro upload da foto como nao publicada,
    depois POST /{page-id}/photo_stories com o photo_id. Retry IMEDIATO,
    na mesma run, ate 3 tentativas com 20 s de espera, para qualquer erro:
    a story sai, em principio, junto ao feed, com retry imediato; so se
    as 3 tentativas imediatas falharem e que vai para a proxima run. Best-effort: devolve o post_id ou True/False, nunca levanta
    excecao, para uma falha na story nao transformar um post do feed ja
    publicado num falhado. Requer FB_PAGE_ID + FB_PAGE_ACCESS_TOKEN (PT) ou
    FB_PAGE_ID_EN + FB_PAGE_ACCESS_TOKEN_EN (EN) â€” nunca faz fallback entre linguas.
    """
    if lang == "en":
        page_id = os.environ.get("FB_PAGE_ID_EN", "").strip()
        page_token = os.environ.get("FB_PAGE_ACCESS_TOKEN_EN", "").strip()
    elif lang == "pt":
        page_id = os.environ.get("FB_PAGE_ID", "").strip()
        page_token = os.environ.get("FB_PAGE_ACCESS_TOKEN", "").strip()
    else:
        page_id = ""
        page_token = ""
    if not page_id or not page_token:
        print(f"[{lang}] Story Facebook: credenciais nao configuradas para '{lang}'; story ignorada.")
        return False
    image_url = story_image_9x16_url(image_url, lang=lang)
    import requests as _r
    import time as _time
    for _attempt in range(1, 4):
        try:
            up = _r.post(
                f"https://graph.facebook.com/v25.0/{page_id}/photos",
                data={"url": image_url, "published": "false", "access_token": page_token},
                timeout=60,
            )
            up_data = up.json()
            photo_id = up_data.get("id")
            if not photo_id:
                print(f"Story Facebook (tentativa {_attempt}/3): erro no upload nao publicado:", up_data)
            else:
                _time.sleep(2)
                res = _r.post(
                    f"https://graph.facebook.com/v25.0/{page_id}/photo_stories",
                    data={"photo_id": photo_id, "access_token": page_token},
                    timeout=60,
                )
                data = res.json()
                if data.get("success"):
                    story_id = str(data.get("post_id") or photo_id)
                    print(f"Story Facebook publicada! Post ID: {story_id}")
                    return story_id
                print(f"Story Facebook (tentativa {_attempt}/3): erro ao publicar:", data)
        except Exception as exc:
            print(f"Story Facebook: resposta incerta ({type(exc).__name__}).")
            return False
        if _attempt < 3:
            print("Story Facebook: a retentar apenas a story, na mesma run, em 20 s...")
            _time.sleep(20)
    print("Story Facebook: falhou apos 3 tentativas na mesma run; sera retentada na proxima run.")
    return False

if __name__ == "__main__":
    main()

