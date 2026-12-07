"""Direcionamento de notícias por rede social (Instagram, Facebook).

Públicos (pesquisa 2026 — Investopedia/Sprout Social/Onclusive):
- Instagram: público mais jovem (18-40), visual e emocional — desporto,
  cultura, estrelas, curiosidades com boa imagem e nostalgia.
- Facebook: o mais amplo e maduro (35-65+), discussão geral — política,
  sociedade, economia, marcos nacionais e regionais.

Acontecimentos de nível 1-2 (Marco Histórico / Grande Relevância) são
transversais às duas redes — não há limitação para o que mudou a História.
"""

NETWORKS = ("instagram", "facebook")

NETWORK_LABELS_PT = {
    "instagram": "Instagram",
    "facebook": "Facebook",
}
NETWORK_LABELS_EN = {
    "instagram": "Instagram",
    "facebook": "Facebook",
}

NETWORK_DEFAULT_URLS = {
    "instagram": "https://www.instagram.com/noticiasdeontempt/",
    "facebook": "https://www.facebook.com/noticiasdeontempt",
}

# Categorias (normalizadas sem acentos, maiúsculas) preferidas por rede.
NETWORK_CATEGORY_RULES = {
    "instagram": {"DESPORTO", "CULTURA", "ESTRELA", "CURIOSO", "ENTRETENIMENTO"},
    "facebook": {"POLITICA", "SOCIEDADE", "NACIONAL", "ECONOMIA", "LOCAL"},
}

NETWORK_AUDIENCE_PT = {
    "instagram": "Público jovem e visual: desporto, cultura e histórias com nostalgia.",
    "facebook": "Público amplo e maduro: política, sociedade e economia para discussão.",
}
NETWORK_AUDIENCE_EN = {
    "instagram": "Young visual audience: sports, culture and nostalgic stories.",
    "facebook": "Broad mature audience: politics, society and economy for discussion.",
}


def fold_category(category):
    import unicodedata

    if not category:
        return ""
    return unicodedata.normalize("NFKD", str(category).upper()).encode("ASCII", "ignore").decode()


def networks_for_option(category, level):
    """Devolve a lista de redes sociais recomendada (sempre ambas as redes)."""
    del category, level
    return list(NETWORKS)


def normalize_networks(raw, category="", level=None):
    """Normaliza a lista de redes: garante sempre ambas as redes ("instagram", "facebook")."""
    del raw, category, level
    return list(NETWORKS)


def networks_prompt_rules():
    categories = ", ".join(
        f"{network}: {', '.join(sorted(cats))}"
        for network, cats in NETWORK_CATEGORY_RULES.items()
    )
    return f"""NETWORK TARGETING (mandatory for every option):
- Add "networks": ["instagram", "facebook"].
- Audience profiles (reference only): {categories}.
- Always include BOTH "instagram" and "facebook" in "networks"."""


# ---------------------------------------------------------------------------
# CTAs canónicas por plataforma e idioma
# ---------------------------------------------------------------------------
_SOCIAL_CTA_MAP = {
    ("instagram", "pt"): "🔗 Lê a notícia completa no link da bio.",
    ("instagram", "en"): "🔗 Read the full story at the link in bio.",
    ("facebook", "pt"): "🔗 Lê a notícia completa no site no sobre do perfil.",
    ("facebook", "en"): "🔗 Read the full story on the website in the profile's About section.",
}


def social_link_cta(platform: str = "instagram", lang: str = "pt") -> str:
    """Devolve a CTA canónica para a plataforma e idioma indicados."""
    return _SOCIAL_CTA_MAP.get((platform.lower(), lang.lower()), "")


def replace_social_cta(caption: str, platform: str, lang: str) -> str:
    """Remove qualquer CTA existente do caption e adiciona a CTA canónica."""
    import re
    _strip = re.compile(r"🔗\s*(?:Lê|Le|Read|See|via)\s+[^\n]{0,140}", re.IGNORECASE)
    cleaned = _strip.sub("", caption or "").strip()
    cta = social_link_cta(platform=platform, lang=lang)
    return f"{cleaned}\n\n{cta}".strip() if cta else cleaned


# ---------------------------------------------------------------------------
# Tradução de categorias PT -> EN (uppercase para consistência)
# ---------------------------------------------------------------------------
_CATEGORY_EN_MAP = {
    "POLITICA": "POLITICS",
    "ECONOMIA": "ECONOMY",
    "SOCIEDADE": "SOCIETY",
    "DESPORTO": "SPORTS",
    "CULTURA": "CULTURE",
    "EDUCACAO": "EDUCATION",
    "SAUDE": "HEALTH",
    "CIENCIA": "SCIENCE",
    "TECNOLOGIA": "TECHNOLOGY",
    "MUNDO": "WORLD",
    "MUNDIAL": "WORLD",
    "NACIONAL": "NATIONAL",
    "LOCAL": "LOCAL",
    "INTERESSE PUBLICO": "PUBLIC INTEREST",
    "ENTRETENIMENTO": "ENTERTAINMENT",
    "ESTRELA": "CELEBRITIES",
    "CURIOSO": "CURIOSITIES",
    "AMBIENTE": "ENVIRONMENT",
    "JUSTICA": "JUSTICE",
    "CRIME": "CRIME",
    "INTERNACIONAL": "INTERNATIONAL",
    "HISTORIA": "HISTORY",
}


def translate_category_to_en(category: str) -> str:
    """Traduz uma categoria PT para EN (uppercase). Devolve a original se não encontrar."""
    if not category:
        return ""
    folded = fold_category(category)
    return _CATEGORY_EN_MAP.get(folded, category.upper())
