"""Mesure de bout en bout : photo de lettre → lignes repérées → lignes lues → adresse (rue, numéro, code postal).

  training/.venv/Scripts/python training/evaluate.py --split test-new-fonts --n 1000
  training/.venv/Scripts/python training/evaluate.py --split test-new-fonts --n 200 --server http://localhost:8799 --code ...

La lecture est « guidée par la liste » : le code postal doit exister en Belgique, et la rue lue est
rapprochée de la rue la plus proche de ce code postal dans BeST. Avec --server, on lit les mêmes lettres
avec le grand modèle (serveur de lecture) pour comparer.
"""
import argparse
import json
import re
import time
import unicodedata
import urllib.request
from collections import defaultdict
from pathlib import Path

import numpy as np
import torch
from PIL import Image

from common import CRNN, HEIGHT, crop_line, decode_greedy, read_labels, to_tensor
from train_detect import CORE, IH, IW, S, Detector, components

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"


def norm(s):
    s = unicodedata.normalize("NFD", str(s).lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def ratio(a, b):
    if not a or not b:
        return 0.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return 1 - prev[-1] / max(len(a), len(b))


class Lexicon:
    def __init__(self, gazetteer: Path):
        data = json.loads(gazetteer.read_text(encoding="utf8"))
        self.streets = defaultdict(list)
        self.cities = defaultdict(set)
        for s in data["streets"]:
            if re.fullmatch(r"\d{4}", s.get("cp", "")):
                self.streets[s["cp"]].append(s["street"])
                if s.get("city"):
                    self.cities[s["cp"]].add(s["city"])
        self.cps = list(self.streets)

    def parse(self, lines):
        """Lignes lues → {num, street, cp, city} rapprochés de la liste des adresses belges."""
        best_cp, cp_line, cp_score = None, -1, 0
        for i, l in enumerate(lines):
            for m in re.finditer(r"(?<!\d)(\d{4})(?!\d)", l.replace("B-", " ")):
                rest = norm(l[m.end():])
                for cp in [c for c in self.cps if ratio(c, m.group(1)) >= 0.75]:   # 0 ou 1 chiffre faux
                    city = max((ratio(norm(c), rest) for c in self.cities[cp]), default=0)
                    score = (cp == m.group(1)) * 1.0 + city
                    if score > cp_score:
                        best_cp, cp_line, cp_score = cp, i, score
        if not best_cp:
            return {"num": None, "street": None, "cp": None}
        best = (0, None, None)
        for i, l in enumerate(lines):
            if i == cp_line:
                continue
            fixed = re.sub(r"(?<=\d)[Oo]|[Oo](?=\d)", "0", re.sub(r"(?<=\d)[lI|]|[lI|](?=\d)", "1", l))   # 1O → 10
            nums = re.findall(r"(?<!\d)(\d{1,4})(?!\d)", fixed)
            text = norm(re.sub(r"\d+\s*[a-zA-Z]?\b|\b(bte|bus|boite)\b.*", " ", l))
            for s in self.streets[best_cp]:
                r = ratio(norm(s), text)
                if r > best[0]:
                    best = (r, s, nums[0] if nums else None)
        return {"num": best[2], "street": best[1] if best[0] >= 0.6 else None, "cp": best_cp}


def deskew(im):
    """Redresse la photo : l'angle retenu est celui où l'encre forme les rangées les plus nettes."""
    g = im.convert("L")
    k = 600 / g.width
    small = g.resize((600, max(8, round(g.height * k))), Image.BILINEAR)
    a = np.asarray(small, np.float32)
    ink = np.clip(np.median(a) - a - 25, 0, None)                 # pixels nettement plus sombres que le papier
    ink_im = Image.fromarray(np.clip(ink * 4, 0, 255).astype(np.uint8))
    best, best_ang = -1, 0.0
    for ang in np.arange(-8, 8.01, 0.5):
        rows = np.asarray(ink_im.rotate(ang, resample=Image.BILINEAR), np.float32).sum(1)
        v = float(np.square(np.diff(rows)).sum())
        if v > best:
            best, best_ang = v, ang
    if abs(best_ang) < 0.25:
        return im, 0.0
    bg = int(np.median(np.asarray(g)))
    return im.convert("L").rotate(best_ang, resample=Image.BICUBIC, fillcolor=bg), best_ang


class Pipeline:
    def __init__(self, dev="cuda"):
        self.dev = dev
        self.det = Detector().to(dev).eval()
        self.det.load_state_dict(torch.load(OUT / "models" / "detect.pt", map_location=dev))
        self.rec = CRNN().to(dev).eval()
        self.rec.load_state_dict(torch.load(OUT / "models" / "lines.pt", map_location=dev))

    @torch.no_grad()
    def boxes(self, im):
        a = 1 - np.asarray(im.convert("L").resize((IW, IH), Image.BILINEAR), np.float32) / 255
        p = torch.sigmoid(self.det(torch.from_numpy(a)[None, None].to(self.dev)).float())[0, 0].cpu().numpy() > 0.5
        sx, sy = im.width / IW * S, im.height / IH * S
        out = []
        for x0, y0, x1, y1 in components(p):
            cy, h = (y0 + y1) / 2 * sy, (y1 - y0) * sy / CORE
            box = [x0 * sx, cy - h / 2, x1 * sx, cy + h / 2]
            if box[1] > im.height * 0.03 and box[3] < im.height * 0.97:     # pas le bord de la photo (coin redressé)
                out.append(box)
        return sorted(out, key=lambda b: b[1])

    @torch.no_grad()
    def read_lines(self, im, boxes):
        texts = []
        for b in boxes:
            c = crop_line(im, [round(v) for v in b], pad=0.15)
            a = to_tensor(c)
            out = self.rec(torch.from_numpy(a)[None, None].to(self.dev))
            texts.append(decode_greedy(out.float())[0])
        return texts


def same_num(a, b):
    return a is not None and b is not None and re.match(r"\d+", str(a)).group() == re.match(r"\d+", str(b)).group()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test-new-fonts")
    ap.add_argument("--n", type=int, default=1000)
    ap.add_argument("--server")
    ap.add_argument("--code", default="")
    ap.add_argument("--no-deskew", action="store_true")
    a = ap.parse_args()
    rows = read_labels(OUT / a.split)[:a.n]
    lex = Lexicon(ROOT.parent / "server" / "data" / "gazetteer.json")
    pipe = Pipeline()
    stats = defaultdict(int)
    times = []
    for r in rows:
        im = Image.open(r["path"])
        t0 = time.perf_counter()
        if not a.no_deskew:
            im, _ = deskew(im)
        lines = pipe.read_lines(im, pipe.boxes(im))
        got = lex.parse(lines)
        times.append(time.perf_counter() - t0)
        ok_s, ok_c, ok_n = got["street"] == r["street"], got["cp"] == r["cp"], same_num(got["num"], r["num"])
        kind = "manuscrit" if r["hand"] else "imprimé"
        stats[kind] += 1
        stats[kind + " adresse"] += ok_s and ok_c and ok_n
        stats["rue"] += ok_s; stats["cp"] += ok_c; stats["num"] += ok_n; stats["n"] += 1
        if a.server:
            req = urllib.request.Request(a.server + "/read", data=r["path"].read_bytes(), method="POST",
                                         headers={"Content-Type": "image/jpeg", "X-Access-Code": a.code})
            t1 = time.perf_counter()
            try:
                d = json.loads(urllib.request.urlopen(req, timeout=120).read())
            except Exception as e:
                d = {}
            stats["srv_s"] += time.perf_counter() - t1
            sok = d.get("street") == r["street"] and d.get("cp") == r["cp"] and same_num(d.get("num"), r["num"])
            stats["srv " + kind + " adresse"] += sok
    n = stats["n"]
    print(f"{n} lettres ({a.split}) · petit modèle : {np.mean(times) * 1000:.0f} ms par lettre sur la carte graphique")
    print(f"  rue juste {stats['rue'] / n:.1%} · code postal juste {stats['cp'] / n:.1%} · numéro juste {stats['num'] / n:.1%}")
    for k in ("imprimé", "manuscrit"):
        if stats[k]:
            line = f"  {k:9s} : adresse complète juste {stats[k + ' adresse'] / stats[k]:.1%}"
            if a.server:
                line += f"   (grand modèle : {stats['srv ' + k + ' adresse'] / stats[k]:.1%})"
            print(line)
    if a.server:
        print(f"  grand modèle : {stats['srv_s'] / n * 1000:.0f} ms par lettre")


if __name__ == "__main__":
    main()
