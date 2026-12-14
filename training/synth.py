"""Générateur d'enveloppes fabriquées, pour entraîner le petit modèle de lecture d'adresses.

Chaque image est une lettre avec un bloc d'adresse belge réelle (BeST, server/data/gazetteer.json),
écrit avec une police manuscrite ou imprimée, puis abîmée comme une vraie photo
(papier, encre, inclinaison, flou, ombre, compression).

Sortie (dossier --out, hors de Git) :
  images/000001.jpg ...
  labels.jsonl  une ligne par image :
    {"file", "lines": [texte de chaque ligne], "boxes": [[x0,y0,x1,y1] par ligne],
     "num", "street", "cp", "city", "hand": true si police manuscrite, "font"}
Les boîtes servent à entraîner le repérage des lignes, le texte des lignes à entraîner la lecture.

Exemples :
  py training/synth.py --count 200 --out training/out/essai
  py training/synth.py --count 50000 --board server/data/board.json --out training/out/synth
"""
import argparse
import json
import math
import random
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
WIN_FONTS = Path("C:/Windows/Fonts")

# Polices présentes sur Windows. Ajoutez d'autres polices (.ttf/.otf, par ex. manuscrites libres de Google Fonts)
# dans training/fonts/ : les noms contenant hand, script, write, marker... comptent comme manuscrits.
HAND = ["Inkfree.ttf", "segoepr.ttf", "segoesc.ttf", "mvboli.ttf", "BRADHITC.TTF", "LHANDW.TTF",
        "ITCKRIST.TTF", "comic.ttf", "comici.ttf", "Gabriola.ttf"]
PRINT = ["arial.ttf", "calibri.ttf", "times.ttf", "cour.ttf", "verdana.ttf", "consola.ttf", "tahoma.ttf",
         "georgia.ttf", "segoeui.ttf", "arialbd.ttf"]
# Polices jamais vues à l'entraînement, pour mesurer honnêtement la lecture d'une écriture inconnue.
HELDOUT = {"LHANDW.TTF", "segoesc.ttf", "georgia.ttf"}
HAND_WORDS = re.compile(r"hand|script|writ|marker|kalam|caveat|shadows|indie|patrick|gloria|rock|sacramento|dancing|homemade|reenie|nanum|cursive", re.I)

FIRST = ["Jean", "Marie", "Luc", "Sophie", "Pierre", "Anne", "Michel", "Nathalie", "Philippe", "Isabelle", "Marc",
         "Christine", "Thomas", "Julie", "Nicolas", "Laura", "Kevin", "Sarah", "Olivier", "Emma", "Jan", "Els",
         "Pieter", "An", "Wim", "Lotte", "Mohamed", "Fatima", "Youssef", "Ana", "Paolo", "Giulia", "Bart", "Ines"]
LAST = ["Dupont", "Lambert", "Martin", "Dubois", "Leclercq", "Peeters", "Janssens", "Maes", "Jacobs", "Mertens",
        "Willems", "Claes", "Goossens", "Wouters", "De Smet", "Renard", "Simon", "Laurent", "Lejeune", "Collard",
        "Henrard", "Gilson", "Pirard", "Delvaux", "El Amrani", "Rossi", "Nguyen", "Van Damme", "Lemaire", "Hubert"]
TITLE = ["", "", "", "M. ", "Mme ", "Monsieur ", "Madame ", "Famille ", "Mr ", "Mevr. ", "Dhr. "]


def load_fonts(extra: Path):
    fonts = []
    for names, hand in ((HAND, True), (PRINT, False)):
        for n in names:
            p = WIN_FONTS / n
            if p.exists():
                fonts.append((p, hand))
    if extra.exists():
        for p in sorted(extra.glob("*.[ot]tf")):
            fonts.append((p, bool(HAND_WORDS.search(p.stem))))
    if not fonts:
        sys.exit("Aucune police trouvée (C:/Windows/Fonts ou training/fonts/).")
    return fonts


def load_streets(gazetteer: Path, board: Path | None):
    data = json.loads(gazetteer.read_text(encoding="utf8"))
    streets = [s for s in data["streets"] if s.get("street") and re.fullmatch(r"\d{4}", s.get("cp", ""))]
    favored = []
    if board and board.exists():
        # Rues du tableau de tri : tirées plus souvent (ce sont celles que le facteur scanne vraiment).
        text = json.loads(board.read_text(encoding="utf8")).get("text", "")
        keys = set()
        for line in text.splitlines():
            m = re.match(r"\??\s*(\d{4})\s+\S+\s+(.+?)(?:\s+\d+-\d+.*)?$", line.strip())
            if m:
                keys.add((m.group(1), m.group(2).strip().lower()))
        favored = [s for s in streets if (s["cp"], s["street"].lower()) in keys]
    return streets, favored


def pick_address(rng, streets, favored):
    s = rng.choice(favored) if favored and rng.random() < 0.5 else rng.choice(streets)
    lo, hi = max(1, int(s.get("min") or 1)), max(1, int(s.get("max") or 150))
    num = str(rng.randint(lo, max(lo, min(hi, lo + 300))))
    if rng.random() < 0.08:
        num += rng.choice(["A", "B", "a", "b", " bte 2", " bte 1", "/3", " bus 4"])
    name = (rng.choice(TITLE) + rng.choice(FIRST) + " " + rng.choice(LAST)).strip()
    if rng.random() < 0.15:
        name = name.upper()
    street, city = s["street"], s.get("city") or ""
    # Mises en page courantes : « Rue Basse 12 » (belge), « 12 rue Basse » (française), « Rue Basse, 12 ».
    style = rng.random()
    if style < 0.55:
        l2 = f"{street} {num}"
    elif style < 0.8:
        l2 = f"{num} {street[0].lower() + street[1:] if rng.random() < 0.5 else street}"
    else:
        l2 = f"{street}, {num}"
    l3 = f"{s['cp']} {city.upper() if rng.random() < 0.35 else city}"
    if rng.random() < 0.15:
        l3 = "B-" + l3
    lines = [name, l2, l3]
    if rng.random() < 0.08:
        lines.append(rng.choice(["BELGIQUE", "Belgique", "BELGIË"]))
    if rng.random() < 0.1:
        lines.insert(1, rng.choice(["Appartement 3", "c/o " + rng.choice(LAST), "Résidence Les Tilleuls", "2e étage"]))
    if rng.random() < 0.2:
        lines = [l.upper() for l in lines]
    return lines, {"num": num, "street": street, "cp": s["cp"], "city": city}


def paper(rng, w, h):
    base = np.array(rng.choice([(250, 250, 247), (245, 240, 228), (236, 232, 220), (255, 255, 255),
                                (232, 214, 182), (220, 225, 232), (250, 245, 235)]), np.float32)
    img = np.ones((h, w, 3), np.float32) * base
    img += np.random.normal(0, rng.uniform(1, 6), (h, w, 1))                  # grain du papier
    gy, gx = np.mgrid[0:h, 0:w]
    ang, k = rng.uniform(0, 2 * math.pi), rng.uniform(0, 45)                 # éclairage inégal
    img -= (k * ((gx / w - 0.5) * math.cos(ang) + (gy / h - 0.5) * math.sin(ang)))[..., None]
    return Image.fromarray(np.clip(img, 0, 255).astype(np.uint8))


def decorate(rng, im, draw, block):
    w, h = im.size
    if rng.random() < 0.6:                                                    # timbre ou empreinte
        sw, sh = rng.randint(70, 130), rng.randint(80, 150)
        x, y = w - sw - rng.randint(15, 60), rng.randint(15, 60)
        col = tuple(rng.randint(40, 220) for _ in range(3))
        draw.rectangle([x, y, x + sw, y + sh], fill=col)
        if rng.random() < 0.5:
            draw.ellipse([x - 60, y + 10, x + 40, y + 110], outline=(60, 60, 70), width=2)
    if rng.random() < 0.35:                                                   # fenêtre d'enveloppe
        x0, y0, x1, y1 = block
        draw.rounded_rectangle([x0 - 25, y0 - 20, x1 + 25, y1 + 20], radius=12, outline=(190, 190, 190), width=2)
    if rng.random() < 0.4:                                                    # expéditeur en petit, en haut à gauche
        f = ImageFont.truetype(str(WIN_FONTS / "arial.ttf"), rng.randint(14, 20)) if (WIN_FONTS / "arial.ttf").exists() else None
        if f:
            for i, t in enumerate([rng.choice(LAST) + " SPRL", "Avenue Louise 54", "1050 Bruxelles"]):
                draw.text((rng.randint(20, 50), 25 + i * 22), t, fill=(80, 80, 90), font=f)


def render(rng, lines, fonts):
    fpath, hand = rng.choice(fonts)
    size = rng.randint(34, 56) if hand else rng.randint(26, 42)
    font = ImageFont.truetype(str(fpath), size)
    w, h = rng.randint(1100, 1500), rng.randint(650, 950)
    im = paper(rng, w, h)
    ink = rng.choice([(20, 25, 90), (15, 15, 20), (40, 40, 45), (10, 40, 120), (70, 20, 20)]) if hand else (20, 20, 25)
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    gap = int(size * rng.uniform(1.15, 1.6))
    x0 = int(w * rng.uniform(0.3, 0.5))
    y = int(h * rng.uniform(0.38, 0.55))
    boxes = []
    for i, text in enumerate(lines):
        # Manuscrit : chaque ligne un peu décalée et de taille variable.
        lx = x0 + (rng.randint(-25, 40) if hand else 0)
        ly = y + i * gap + (rng.randint(-6, 6) if hand else 0)
        f = font if not hand else ImageFont.truetype(str(fpath), max(18, size + rng.randint(-4, 4)))
        if hand and rng.random() < 0.7:
            # Écriture moins régulière qu'une police : chaque lettre un peu décalée, espacement irrégulier.
            x, bx = lx, None
            drift = 0.0
            for ch in text:
                drift = max(-6, min(6, drift + rng.uniform(-1.2, 1.2)))
                pos = (x, ly + drift + rng.uniform(-1.5, 1.5))
                draw.text(pos, ch, font=f, fill=ink + (255,))
                b = draw.textbbox(pos, ch, font=f) if ch.strip() else None
                if b:
                    bx = b if bx is None else (min(bx[0], b[0]), min(bx[1], b[1]), max(bx[2], b[2]), max(bx[3], b[3]))
                x += f.getlength(ch) * rng.uniform(0.88, 1.12)
        else:
            draw.text((lx, ly), text, font=f, fill=ink + (255,))
            bx = draw.textbbox((lx, ly), text, font=f)
        boxes.append([round(bx[0]), round(bx[1]), round(bx[2]), round(bx[3])])
    block = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
    if block[2] > w - 10:                                                     # ligne trop longue : on recommence plus petit
        return None
    decorate(rng, im, ImageDraw.Draw(im), block)
    if hand and rng.random() < 0.5:
        layer = layer.filter(ImageFilter.GaussianBlur(rng.uniform(0.3, 0.8)))   # encre qui bave un peu
    im = Image.alpha_composite(im.convert("RGBA"), layer).convert("RGB")

    # Inclinaison de la lettre dans la photo : les boîtes suivent la rotation.
    ang = rng.uniform(-6, 6)
    im2 = im.rotate(ang, resample=Image.BICUBIC, expand=True, fillcolor=tuple(rng.randint(30, 120) for _ in range(3)))
    cx, cy, ncx, ncy = w / 2, h / 2, im2.width / 2, im2.height / 2
    a = math.radians(-ang)

    def rot(px, py):
        dx, dy = px - cx, py - cy
        return ncx + dx * math.cos(a) - dy * math.sin(a), ncy + dx * math.sin(a) + dy * math.cos(a)

    rboxes = []
    for b in boxes:
        pts = [rot(b[0], b[1]), rot(b[2], b[1]), rot(b[0], b[3]), rot(b[2], b[3])]
        rboxes.append([round(min(p[0] for p in pts)), round(min(p[1] for p in pts)),
                       round(max(p[0] for p in pts)), round(max(p[1] for p in pts))])

    # Défauts de photo : flou de mise au point ou de bougé, ombre, taille réduite.
    if rng.random() < 0.4:
        im2 = im2.filter(ImageFilter.GaussianBlur(rng.uniform(0.4, 1.6)))
    if rng.random() < 0.25:
        sh = Image.new("L", im2.size, 0)
        ImageDraw.Draw(sh).polygon([(0, 0), (im2.width * rng.uniform(0.2, 0.7), 0), (0, im2.height * rng.uniform(0.3, 1))], fill=int(rng.uniform(40, 110)))
        im2 = Image.composite(Image.new("RGB", im2.size, (0, 0, 0)), im2, sh.filter(ImageFilter.GaussianBlur(40)))
    k = rng.uniform(0.75, 1.1)
    if abs(k - 1) > 0.02:
        im2 = im2.resize((round(im2.width * k), round(im2.height * k)), Image.BILINEAR)
        rboxes = [[round(v * k) for v in b] for b in rboxes]
    if rng.random() < 0.1:
        im2 = ImageOps.grayscale(im2).convert("RGB")
    return im2, rboxes, hand, fpath.name


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--count", type=int, default=1000)
    ap.add_argument("--out", type=Path, default=ROOT / "training" / "out" / "synth")
    ap.add_argument("--gazetteer", type=Path, default=ROOT / "server" / "data" / "gazetteer.json")
    ap.add_argument("--board", type=Path, default=ROOT / "server" / "data" / "board.json",
                    help="tableau de tri : ses rues sont tirées une fois sur deux")
    ap.add_argument("--fonts", type=Path, default=ROOT / "training" / "fonts")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--start", type=int, default=1, help="numéro de la première image (plusieurs générateurs en parallèle)")
    ap.add_argument("--heldout", choices=["exclude", "only"],
                    help="polices de test (%s) : 'exclude' pour l'entraînement, 'only' pour la mesure" % ", ".join(HELDOUT))
    a = ap.parse_args()

    rng = random.Random(a.seed)
    np.random.seed(a.seed)
    fonts = load_fonts(a.fonts)
    if a.heldout:
        fonts = [f for f in fonts if (f[0].name in HELDOUT) == (a.heldout == "only")]
    streets, favored = load_streets(a.gazetteer, a.board)
    (a.out / "images").mkdir(parents=True, exist_ok=True)
    print(f"{len(streets)} rues belges, dont {len(favored)} du tableau · {len(fonts)} polices "
          f"({sum(h for _, h in fonts)} manuscrites)")
    with open(a.out / "labels.jsonl", "w", encoding="utf8") as out:
        n, last = 0, a.start + a.count - 1
        n = a.start - 1
        while n < last:
            lines, addr = pick_address(rng, streets, favored)
            r = render(rng, lines, fonts)
            if r is None:
                continue
            im, boxes, hand, font = r
            n += 1
            name = f"{n:06d}.jpg"
            im.save(a.out / "images" / name, quality=rng.randint(55, 92))
            out.write(json.dumps({"file": name, "lines": lines, "boxes": boxes, **addr, "hand": hand, "font": font},
                                 ensure_ascii=False) + "\n")
            if n % 500 == 0:
                print(f"  {n}/{last}", flush=True)
    print(f"✔ {a.count} images dans {a.out}")


if __name__ == "__main__":
    main()
