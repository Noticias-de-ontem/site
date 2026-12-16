"""Extract only facts present in an archived article. No editorial scores."""
import html
import json
import re
import unicodedata
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

from lxml import html as dom

from archive_routes import date_hint

_TYPOGRAPHY = {n: bytes([n]).decode("cp1252", errors="ignore") for n in range(128, 160)}
_TYPOGRAPHY.update(dict.fromkeys(map(ord, "\u00ad\u200b\u2060\ufeff"), None))


def clean(value):
    text = " ".join(html.unescape(str(value or "")).split())
    if re.search(r"Ã[^\sA-Z]|Â[^\sA-Z]|â€", text):
        for codec in ("cp1252", "latin1"):
            try:
                text = text.encode(codec).decode("utf-8")
                break
            except UnicodeError:
                continue
    return unicodedata.normalize("NFC", text.translate(_TYPOGRAPHY)).strip()


def iso_day(value):
    raw = str(value).strip()
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date().isoformat()
    except (ValueError, TypeError):
        pass
    # Some publishers use an RFC 822 date in an explicit publication field.
    # Do not let the permissive email parser infer an incomplete timestamp.
    if re.fullmatch(r"[A-Za-z]{3}, \d{1,2} [A-Za-z]{3} \d{4} \d\d:\d\d:\d\d (?:GMT|UTC|[+-]\d{4})", raw):
        try:
            dt = parsedate_to_datetime(raw)
            if ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[dt.weekday()] == raw[:3]:
                return dt.date().isoformat()
        except (ValueError, TypeError, OverflowError):
            pass
    return ""


PUBLICATION_FIELDS = (
    "article:published_time", "og:published_time", "datepublished", "pubdate",
    "publishdate", "sailthru.date", "parsely-pub-date", "dc.date.issued", "impresa:publisheddate",
)
DATE_SOURCES = {"meta:" + k for k in PUBLICATION_FIELDS} | {
    "jsonld:datePublished", "time:published", "byline:article-title", "byline:main-article-date-info",
    "byline:publico-print", "byline:datePublished",
}
_MONTHS = "jan fev mar abr mai jun jul ago set out nov dez".split()
_PT_MONTHS = "janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro dezembro".split()
_PT_DAYS = "segunda-feira terça-feira quarta-feira quinta-feira sexta-feira sábado domingo".split()


def _print_article(doc, url):
    """Recognise the dated byline of a single archived Público print article."""
    if urlsplit(url).hostname != "jornal.publico.pt":
        return None
    headers = doc.xpath('//p[.//a[@name="topo"]//strong][.//sup]')
    if len(headers) != 1:
        return None
    header = headers[0]
    labels = header.xpath('.//sup')
    if len(labels) != 1:
        return None
    label = _text(labels[0])
    match = re.fullmatch(r"([\w-]+),\s*(\d{1,2}) de (\w+) de (\d{4})", label.casefold())
    if not match or match[3] not in _PT_MONTHS:
        return None
    try:
        issued = datetime(int(match[4]), _PT_MONTHS.index(match[3]) + 1, int(match[2]))
    except ValueError:
        return None
    if _PT_DAYS[issued.weekday()] != match[1]:
        return None
    title = _text(header.xpath('.//a[@name="topo"]//strong')[0])
    if not _usable(title) or title.endswith(("…", "...")):
        return None
    return header, title, issued.date().isoformat(), label


def _byline_day(value):
    """Local publication labels only, never unrestricted page text."""
    text = clean(value).lower()
    if re.search(r"\b(?:atuali|actuali|modific|update)", text):
        return ""
    numeric = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})\s*(?:-\s*)?\d{1,2}:\d{2}\b", text)
    spelled = re.match(r"^(\d{1,2})\s+([a-z]{3})\.?,?\s+(\d{4}),?\s+\d{1,2}:\d{2}\b", text)
    if numeric:
        day, month, year = map(int, numeric.groups())
    elif spelled and spelled[2] in _MONTHS:
        day, month, year = int(spelled[1]), _MONTHS.index(spelled[2]) + 1, int(spelled[3])
    else:
        return ""
    return iso_day(f"{year:04d}-{month:02d}-{day:02d}")


def _articles(doc, belongs):
    for script in doc.xpath('//script[contains(@type,"ld+json")]'):
        if not belongs(script):
            continue
        try:
            payload = json.loads(script.text or "")
        except (ValueError, RecursionError):
            continue
        nodes = payload if isinstance(payload, list) else [payload]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            for key in ("@graph", "mainEntity"):
                nested = node.get(key)
                if isinstance(nested, list):
                    nodes.extend(nested)
                elif isinstance(nested, dict):
                    nodes.append(nested)
            if re.search(r"article|reportagenews|blogposting", str(node.get("@type", "")), re.I):
                yield node


def _text(node):
    return clean(" ".join(node.itertext()))


def _usable(text):
    return (len(text) >= 12 and "\ufffd" not in text and
            not re.search(r"página (?:arquivada|não encontrada)|arquivo\.pt|erro 404|"
                          r"subscreva (?:a |o )?|newsletter|utilizamos cookies|"
                          r"política de privacidade|ative o javascript|aceda à sua conta|"
                          r"^siga o tópico .+? e receba um alerta|^\d+º ano consecutivo obrigado pela sua confiança|"
                          r"^untitled document|^assine (?:o |a )?|^as últimas notícias, opinião, fotos|"
                          r"^as notícias não têm hora marcada|é um título incontornável no panorama|"
                          r"é o site da revista\b|^(?:\w+\s*[-|]\s*)?not[ií]cias, opini[aã]o, cr[oó]nicas", text, re.I))


def lead_photos(raw, url, stamp):
    """Return only archived lead figures or social preview images of this article."""
    if not raw or not re.fullmatch(r"\d{14}", stamp):
        return []
    doc = dom.fromstring(raw[:2 * 1024 * 1024])
    figures = doc.xpath('(//figure[not(ancestor::aside or ancestor::nav or ancestor::li)]'
                        '[ancestor::header or contains(@class,"article-head-image") or ancestor::article]'
                        '//img[not(ancestor::a)])[1]')
    links = [fig.get("data-src") or fig.get("src") for fig in figures]
    links.extend(doc.xpath('//meta[@property="og:image" or @name="twitter:image"]/@content'))
    photos = []
    for link in links:
        if not link:
            continue
        original = re.sub(r"^(?:https?:)?//arquivo\.pt/(?:noFrame/replay|wayback)/\d{14}(?:im_)?/", "", link)
        original = urljoin(url, original)
        parts = urlsplit(original)
        if not parts.hostname or parts.scheme not in ("http", "https") or parts.username is not None:
            continue
        if parts.hostname == "arquivo.pt" or re.search(r"(?:logo|placeholder|default[-_]?image|favicon|sprite)", original, re.I):
            continue
        archived = f"https://arquivo.pt/noFrame/replay/{stamp}im_/{original}"
        if archived not in photos:
            photos.append(archived)
    return photos[:3]


def extract_article(raw, url, stamp, domain="", *, max_bytes=2 * 1024 * 1024,
                    reject_later_updates=False):
    if not raw or not re.fullmatch(r"\d{14}", stamp):
        return None
    data = raw[:max_bytes]
    # Some archived documents have no declaration. Prefer valid UTF-8.
    try:
        data.decode("utf-8")
        encoding = "utf-8"
    except UnicodeError:
        encoding = None if re.search(br"charset\s*=", data[:4096], re.I) else "windows-1252"
    doc = dom.fromstring(data, parser=dom.HTMLParser(encoding=encoding, recover=True))
    primary = next(iter(doc.xpath("//article[.//h1][not(ancestor::aside or ancestor::nav or ancestor::footer)]")), None)

    def belongs(node):
        # A sidebar inside the primary article may contain its publication time.
        # Other article cards and their timestamps cannot date this story.
        for parent in node.iterancestors():
            if parent.tag == "head":
                return True
            if parent.tag == "article":
                return parent is primary if primary is not None else not any(
                    p.tag in ("aside", "nav", "footer") for p in parent.iterancestors())
            if parent.tag in ("nav", "footer"):
                return False
            if parent.tag == "aside" and primary is None:
                return False
        return primary is None

    meta, dates = {}, []
    for node in doc.xpath("//meta[@content]"):
        if not belongs(node):
            continue
        key = (node.get("property") or node.get("name") or node.get("itemprop") or "").lower()
        if key and node.get("content"):
            value = clean(node.get("content"))
            meta.setdefault(key, value)
            if key in PUBLICATION_FIELDS:
                dates.append((value, "meta:" + key))
    structured = list(_articles(doc, belongs))
    if reject_later_updates:
        # A live publisher page may have changed since the indexed capture.
        # Reject explicit later updates before using its text as historical evidence.
        modified_fields = {"article:modified_time", "og:updated_time", "datemodified",
                           "dc.date.modified", "lastmodified", "dateupdated"}
        modified = [a.get("dateModified") for a in structured]
        for node in doc.xpath("//meta[@content] | //time[@datetime]"):
            key = (node.get("property") or node.get("name") or node.get("itemprop") or "").lower()
            if belongs(node) and key in modified_fields:
                modified.append(node.get("content") or node.get("datetime"))
        capture_day = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
        if any(day > capture_day for value in modified if (day := iso_day(value))):
            return None
    dates.extend((a.get("datePublished"), "jsonld:datePublished") for a in structured)
    byline_evidence = []
    printed = _print_article(doc, url)
    if printed:
        dates.append((printed[2], "byline:publico-print"))
        byline_evidence.append([printed[3], "byline:publico-print"])
    for node in doc.xpath('//header//p[@itemprop="datePublished"][@datetime]'):
        if not belongs(node) or any(p.tag in ("aside", "nav", "footer") for p in node.iterancestors()):
            continue
        value = node.get("datetime")
        if iso_day(value):
            dates.append((value, "byline:datePublished"))
    for node in doc.xpath("//time[@datetime]"):
        if not belongs(node):
            continue
        label = " ".join(node.get(key, "") for key in ("itemprop", "class", "id"))
        parent_class = node.getparent().get("class", "")
        if "meta-timestamp" in parent_class.split():
            label += " " + parent_class
        if ("pubdate" in node.attrib or re.search(r"datepublished|publish|publica|pubdate|entry-date", label, re.I)) and not re.search(r"modifi|atualiza|update", label, re.I):
            raw_date = node.get("datetime")
            if iso_day(raw_date):
                dates.append((raw_date, "time:published"))
            elif "published" in parent_class.split() and _byline_day(raw_date):
                dates.append((_byline_day(raw_date), "time:published"))
                byline_evidence.append([raw_date, "time:published"])
    for node in doc.xpath('//p[@class="date"][contains(../@class,"noticia-title")] | '
                          '//span[contains(@class,"main-article-date-info")][contains(../@class,"main-article-data")]'):
        if not belongs(node):
            continue
        text = _text(node)
        day = _byline_day(text)
        if day:
            field = "byline:article-title" if node.tag == "p" else "byline:main-article-date-info"
            dates.append((day, field))
            byline_evidence.append([text[:100], field])
    evidence = [(clean(value), kind) for value, kind in dates if iso_day(value)]
    days = {iso_day(value) for value, _ in evidence}
    published, kind = evidence[0] if len(days) == 1 else ("", "")
    if published and published[4:5] != "-":
        published = iso_day(published)
    capture = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
    if published and iso_day(published) > capture:
        published, kind = "", ""
    if not published and evidence:
        kind = "conflict:" + json.dumps(evidence, ensure_ascii=False)
    for node in doc.xpath("//script|//style|//nav|//footer|//aside|//form|//noscript"):
        node.drop_tree()
    headings = [_text(n) for n in doc.xpath("//article//h1|//main//h1") if belongs(n)]
    if printed:
        headings.insert(0, printed[1])
    headings += [clean(a.get("headline")) for a in structured]
    headings += [meta.get("og:title", ""), *[_text(n) for n in doc.xpath("//h1|//title")]]
    title = next((h for h in headings if _usable(h) and not re.search(r"(?:\.{3}|…|[-|:])$", h)), "")
    if not title:
        return None
    paragraphs = (primary.xpath(".//p") if primary is not None else
                  (doc.xpath("//article//p") or doc.xpath("//main//p") or doc.xpath("//p")))
    if printed:
        paragraphs = printed[0].xpath("following-sibling::p")
    leads = []
    for p in paragraphs:
        if primary is not None and not belongs(p):
            continue
        text = _text(p)
        if len(text) > 40 and _usable(text) and text not in leads:
            leads.append(text)
        if len(leads) == 8:
            break
    descriptions = [meta.get("og:description", ""), meta.get("description", "")]
    descriptions.extend(clean(a.get("description")) for a in structured)
    leads = [s for s in leads if len(s) <= 12000]
    descriptions = [s for s in descriptions if len(s) > 40 and _usable(s)]
    context = " ".join(dict.fromkeys(leads or descriptions))
    if not context:
        return None
    # Prefer the article lead to generic social descriptions in older templates.
    older_template = bool(byline_evidence)
    candidates = (leads + descriptions) if older_template else (descriptions + leads)
    summary = next((s for s in candidates if len(s) <= 550 and s != title
                    and not s.endswith(("…", "...", ",", ":", ";", ">", "|", " -"))
                    and (s in leads or s.endswith((".", "!", "?", "»", "”", '"')))), "")
    if not summary:
        summary = next((s for s in re.split(r"(?<=[.!?])\s+", context)
                        if 40 <= len(s) <= 550 and _usable(s) and s.endswith((".", "!", "?"))
                        and not s.endswith("...")), "")
    if not summary:
        return None
    return dict(url=url, source_url=f"https://arquivo.pt/wayback/{stamp}/{url}",
                year=(published or capture)[:4], title=title, global_context=context,
                ai_summary=summary, archive_capture_at=stamp, archive_capture_date=capture,
                source_published_at=published, source_url_date=date_hint(url),
                source_date_evidence=kind, publication_evidence=evidence,
                byline_evidence=byline_evidence,
                source_date_status="metadata_available" if published else
                ("conflict" if evidence else "date_not_found"),
                source_profile=domain or urlsplit(url).hostname, domain=domain or urlsplit(url).hostname,
                source_platform="arquivo.pt", published=False)
