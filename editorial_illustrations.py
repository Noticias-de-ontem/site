"""Lightweight, topic-based illustrations for posts without a suitable photo."""
import hashlib
import re
import unicodedata

from PIL import Image, ImageDraw, ImageFilter


_TOPICS = (
    ("education", r"universidade|ensino|escola|propinas?|estudantes?|educacao|college|school|education"),
    ("books", r"livraria|livros?|biblioteca|bookshop|books?|library"),
    ("justice", r"tribunal|justica|juiz|acordao|judicial|court|justice"),
    ("transport", r"comboio|carruagem|ferrovia|metro|transportes?|train|railway|rail"),
    ("energy", r"gasoduto|gasoleo|petroleo|combustiveis|energia|armazenagem|pipeline|energy|oil|gas"),
    ("environment", r"biodiversidade|oceanos?|floresta|clima|ambiental|terras|natureza|environment|climate|forest"),
    ("culture", r"teatro|artistas?|companhia de teatro|cinema|cultura|theatre|theater|culture"),
    ("safety", r"psp|gnr|policia|criminalidade|seguranca publica|police|public safety"),
    ("health", r"hospital|saude|medicos?|vacinas?|doenca|health|hospital|vaccine"),
    ("sport", r"futebol|desporto|campeonato|olimpicos|football|sport|stadium"),
    ("society", r"seguranca social|migracoes|imigrantes?|habitacao|sociedade|housing|society"),
    ("economy", r"economia|salarios?|impostos?|banco|financeir[oa]s?|economy|bank|taxes"),
)

_COLOURS = {
    "education": (43, 82, 120), "books": (96, 65, 75), "justice": (55, 74, 105),
    "transport": (37, 91, 107), "energy": (42, 87, 90), "environment": (32, 93, 80),
    "culture": (93, 55, 94), "safety": (44, 71, 108), "health": (35, 91, 101),
    "sport": (41, 90, 72), "economy": (43, 88, 85), "society": (75, 68, 105),
    "city": (45, 75, 98),
}


def illustration_topic(title, category=""):
    folded = unicodedata.normalize("NFKD", f"{title} {category}".casefold())
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    for topic, terms in _TOPICS:
        if re.search(rf"\b(?:{terms})\b", folded):
            return topic
    return "city"


def render_illustration(category, title, size):
    """Draw a labelled editorial scene. It makes no claim to depict the event."""
    topic = illustration_topic(title, category)
    seed = int.from_bytes(hashlib.sha256(str(title).encode("utf-8")).digest()[:4], "big")
    base = _COLOURS[topic]
    canvas = Image.new("RGB", (540, 675))
    draw = ImageDraw.Draw(canvas)
    for y in range(675):
        light = 0.88 - 0.56 * y / 675
        draw.line((0, y, 540, y), fill=tuple(int(13 + c * light) for c in base))
    glow = Image.new("RGBA", canvas.size)
    g = ImageDraw.Draw(glow)
    g.ellipse((300, 10, 590, 290), fill=(109, 207, 204, 40))
    glow = glow.filter(ImageFilter.GaussianBlur(55))
    canvas = Image.alpha_composite(canvas.convert("RGBA"), glow)
    layer = Image.new("RGBA", canvas.size)
    d = ImageDraw.Draw(layer)
    dark = (19, 37, 49, 255)
    mid = (42, 75, 88, 255)
    edge = (103, 169, 178, 230)
    pale = (166, 204, 199, 230)
    warm = (220, 166, 105, 230)

    def box(coords, fill, outline=None, width=2):
        d.rectangle(coords, fill=fill, outline=outline, width=width)

    def line(points, fill=edge, width=2):
        d.line(points, fill=fill, width=width, joint="curve")

    def poly(points, fill, outline=None):
        d.polygon(points, fill=fill, outline=outline)

    # Distant horizon and a textured foreground anchor every scene.
    poly([(0, 330), (80, 310), (175, 327), (282, 300), (400, 318), (540, 287),
          (540, 675), (0, 675)], (*base, 255))
    poly([(0, 395), (160, 371), (310, 383), (540, 358), (540, 675), (0, 675)], dark)

    if topic == "environment":
        poly([(0, 290), (105, 125), (196, 241), (289, 106), (430, 250), (540, 150),
              (540, 367), (0, 367)], mid, edge)
        poly([(68, 185), (105, 125), (147, 180), (112, 165), (97, 181)], pale)
        poly([(243, 163), (289, 106), (346, 174), (297, 150), (279, 166)], pale)
        for n in range(13):
            x = n * 45 - 15
            y = 273 + (n * 17 + seed) % 40
            poly([(x, y + 72), (x + 21, y), (x + 42, y + 72)], dark, edge)
        for y in (385, 400, 420, 448):
            line([(25, y), (160, y - 9), (310, y + 4), (505, y - 7)], edge, 2)
    elif topic in {"education", "books", "culture"}:
        if topic == "culture":
            box((78, 64, 465, 345), dark, edge, 3)
            d.arc((117, 78, 424, 360), 180, 360, fill=warm, width=5)
            for x, sign in ((83, 1), (457, -1)):
                poly([(x, 65), (x + sign * 95, 65), (x + sign * 45, 175),
                      (x + sign * 68, 325), (x, 345)], (105, 59, 92, 255), warm)
        elif topic == "books":
            for n in range(5):
                y = 170 + n * 38
                x = 70 + (n % 2) * 22
                poly([(x, y), (x + 303, y - 18), (x + 357, y + 4), (x + 54, y + 25)],
                     mid if n % 2 else warm, edge)
                poly([(x + 54, y + 25), (x + 357, y + 4), (x + 357, y + 25),
                      (x + 54, y + 46)], pale, edge)
                poly([(x, y), (x + 54, y + 25), (x + 54, y + 46), (x, y + 21)], dark, edge)
        else:
            box((75, 171, 467, 328), mid, edge, 3)
            poly([(60, 171), (270, 89), (481, 171)], dark, edge)
            for y in (190, 242):
                for x in range(99, 435, 47):
                    box((x, y, x + 25, y + 34), dark, pale)
            box((245, 271, 295, 329), dark, warm, 3)
            for y in (330, 340, 350):
                box((67 - (y - 330), y, 473 + (y - 330), y + 8), mid, edge)
    elif topic == "justice":
        poly([(58, 160), (270, 66), (482, 160)], mid, edge)
        box((75, 160, 465, 181), pale, edge)
        for x in range(102, 430, 65):
            box((x, 187, x + 25, 318), mid, edge)
            line([(x + 7, 193), (x + 7, 312)], pale)
        for y in (320, 333, 346):
            box((75 - (y - 320), y, 465 + (y - 320), y + 10), mid, edge)
    elif topic == "energy" and re.search(r"gasoduto|pipeline", str(title), re.I):
        poly([(0, 270), (135, 231), (280, 260), (420, 217), (540, 240), (540, 390), (0, 390)], mid, edge)
        line([(5, 328), (116, 302), (240, 296), (358, 274), (535, 266)], dark, 29)
        line([(5, 321), (116, 295), (240, 289), (358, 267), (535, 259)], warm, 15)
        for x, y in ((78, 301), (207, 284), (350, 264), (470, 257)):
            line([(x, y + 10), (x + 4, y - 7)], pale, 3)
            line([(x + 2, y + 12), (x + 2, y + 34)], dark, 5)
    elif topic == "energy":
        for x, y, w in ((42, 206, 120), (190, 160, 140), (356, 187, 137)):
            box((x, y + 14, x + w, 319), mid, edge)
            d.ellipse((x, y, x + w, y + 31), fill=mid, outline=pale, width=3)
            d.arc((x, 301, x + w, 333), 0, 180, fill=edge, width=3)
            line([(x + 13, y + 34), (x + 13, 308)], pale)
        line([(0, 344), (170, 344), (170, 322), (365, 322), (365, 351), (540, 351)], warm, 8)
    elif topic == "transport":
        line([(20, 420), (520, 325)], edge, 4)
        line([(30, 452), (525, 347)], edge, 4)
        poly([(66, 236), (356, 189), (477, 230), (491, 282), (425, 309), (78, 349)], mid, pale)
        poly([(356, 189), (477, 230), (491, 282), (425, 309), (407, 248)], dark, edge)
        for x in range(99, 345, 43):
            poly([(x, 247 - (x - 99) // 6), (x + 31, 242 - (x - 99) // 6),
                  (x + 31, 267 - (x - 99) // 6), (x, 272 - (x - 99) // 6)], dark, edge)
        line([(78, 307), (422, 268)], warm, 5)
    elif topic == "health":
        box((108, 123, 435, 340), mid, edge, 3)
        box((225, 85, 319, 140), dark, edge)
        box((263, 95, 280, 130), pale)
        box((254, 104, 289, 120), pale)
        for y in (165, 217, 269):
            for x in range(135, 408, 49):
                box((x, y, x + 27, y + 28), dark, edge)
    elif topic == "economy":
        for n in range(5):
            x, top = 70 + n * 81, 270 - n * 35
            box((x, top, x + 50, 333), mid, edge)
            poly([(x, top), (x + 14, top - 12), (x + 64, top - 12), (x + 50, top)], pale, edge)
        line([(58, 345), (500, 345)], warm, 3)
    else:
        for n in range(9):
            x = n * 65 - 12
            top = 165 + (seed // (n + 1) + 37 * n) % 95
            box((x, top, x + 54, 337), mid, edge)
            for yy in range(top + 14, 320, 25):
                for xx in range(x + 9, x + 46, 17):
                    box((xx, yy, xx + 7, yy + 11), pale)
        if topic == "safety":
            poly([(213, 106), (270, 88), (327, 106), (319, 165), (270, 201), (221, 165)],
                 dark, warm)
        if topic == "sport":
            d.arc((40, 100, 500, 380), 190, 350, fill=warm, width=6)

    for n in range(12):
        y = 435 + n * 21
        line([(0, y), (540, y - 24)], (*base, 105), 1)
    canvas = Image.alpha_composite(canvas, layer).convert("RGB")
    return canvas.resize(size, Image.Resampling.LANCZOS)
