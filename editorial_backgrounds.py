"""Reusable, credited photographs for use when a story has no suitable photo."""
import json
import re
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "assets" / "editorial_backgrounds"


def _fold(value):
    return "".join(c for c in unicodedata.normalize("NFKD", str(value or "").casefold())
                   if not unicodedata.combining(c))


def find_background(title, query="", exclude_urls=()):
    """Return a locally bundled, explicitly illustrative photo and its credit."""
    from PIL import Image

    catalog = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
    text = _fold(f"{title} {query}")
    for item in catalog:
        if item["source_url"] in (exclude_urls or ()) or not re.search(item["match"], text):
            continue
        path = ROOT / item["file"]
        if not path.is_file():
            continue
        try:
            with Image.open(path) as image:
                photo = image.convert("RGB")
            return photo, {key: item[key] for key in
                           ("author", "license", "license_url", "source_url", "description", "description_en", "changes")}
        except OSError:
            continue
    return None, {}


def add_image_credit(caption, credit, lang="pt"):
    """Keep the original attribution in both social captions."""
    if not credit or not credit.get("source_url"):
        return caption
    text = str(caption or "")
    if all(credit.get(key) and credit[key] in text for key in ("source_url", "author", "license_url")):
        return caption
    description = credit.get("description_en" if lang == "en" else "description", "")
    label = "Illustrative image" if lang == "en" else "Imagem ilustrativa"
    changes = "Cropped and composed" if lang == "en" else "Recorte e composição gráfica"
    attribution = (f"{label}{': ' + description if description else ''}.\n"
                   f"{credit['author']} · {credit['license']} · {credit['license_url']}\n"
                   f"{credit['source_url']}\n{changes}.")
    marker = "\n\nThis post" if lang == "en" else "\n\nEste post"
    if marker in text:
        narrative, footer = text.split(marker, 1)
        return f"{narrative}\n\n{attribution}{marker}{footer}"
    return f"{text}\n\n{attribution}"
