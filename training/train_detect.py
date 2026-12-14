"""Entraîne le repérage des lignes du bloc d'adresse (petit réseau qui colorie les lignes de l'adresse).

  training/.venv/Scripts/python training/train_detect.py --epochs 8

Entrée : photo de la lettre réduite à 512 x 352, en niveaux de gris.
Sortie : carte au quart de la taille (128 x 88) où chaque ligne de l'adresse du destinataire est coloriée
(seulement le milieu de la ligne en hauteur, pour que deux lignes voisines restent séparées).
L'expéditeur, les timbres et le reste de l'enveloppe doivent rester vides.
"""
import argparse
import io
import json
from concurrent.futures import ProcessPoolExecutor
import random
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image, ImageFilter
from torch.utils.data import DataLoader, Dataset

from common import read_labels

OUT = Path(__file__).resolve().parent / "out"
IW, IH, S = 512, 352, 4          # taille d'entrée, réduction de la sortie
CORE = 0.6                       # part de la hauteur de ligne coloriée


class Detector(nn.Module):
    def __init__(self):
        super().__init__()

        def conv(i, o, s=1):
            return nn.Sequential(nn.Conv2d(i, o, 3, s, 1, bias=False), nn.BatchNorm2d(o), nn.SiLU())

        self.e1 = nn.Sequential(conv(1, 16, 2), conv(16, 16))           # 1/2
        self.e2 = nn.Sequential(conv(16, 32, 2), conv(32, 32))          # 1/4
        self.e3 = nn.Sequential(conv(32, 64, 2), conv(64, 64))          # 1/8
        self.e4 = nn.Sequential(conv(64, 96, 2), conv(96, 96), conv(96, 96))   # 1/16
        self.d3 = conv(96 + 64, 64)
        self.d2 = conv(64 + 32, 32)
        self.head = nn.Conv2d(32, 1, 1)

    def forward(self, x):
        e2 = self.e2(self.e1(x)); e3 = self.e3(e2); e4 = self.e4(e3)
        d3 = self.d3(torch.cat([F.interpolate(e4, size=e3.shape[2:], mode="bilinear", align_corners=False), e3], 1))
        d2 = self.d2(torch.cat([F.interpolate(d3, size=e2.shape[2:], mode="bilinear", align_corners=False), e2], 1))
        return self.head(d2)                                             # (B, 1, IH/4, IW/4)


def target(boxes, sx, sy):
    m = np.zeros((IH // S, IW // S), np.float32)
    for x0, y0, x1, y1 in boxes:
        cy, h = (y0 + y1) / 2 * sy / S, (y1 - y0) * sy / S
        a, b = int(round(cy - h * CORE / 2)), int(round(cy + h * CORE / 2))
        m[max(0, a):max(a + 1, b), max(0, int(x0 * sx / S)):int(x1 * sx / S) + 1] = 1
    return m


PACK_W = 768                     # photos gardées réduites à cette largeur (assez pour l'entrée de 512 px)


def _shrink(r):
    im = Image.open(r["path"]).convert("L")
    k = PACK_W / im.width
    im = im.resize((PACK_W, round(im.height * k)), Image.BILINEAR)
    buf = io.BytesIO(); im.save(buf, "JPEG", quality=90)
    return buf.getvalue(), [[v * k for v in b] for b in r["boxes"]]


def pack(split, rows):
    """Photos réduites regroupées dans un seul fichier (lu d'un bloc, gardé en mémoire), boîtes à la même échelle."""
    d = OUT / "detect"; d.mkdir(parents=True, exist_ok=True)
    data, meta = d / f"{split}.bin", d / f"{split}.json"
    if not meta.exists():
        pos, boxes = [0], []
        with open(data, "wb") as f, ProcessPoolExecutor() as ex:
            for b, bx in ex.map(_shrink, rows, chunksize=32):
                f.write(b); pos.append(pos[-1] + len(b)); boxes.append(bx)
        meta.write_text(json.dumps({"offsets": pos, "boxes": boxes}), encoding="utf8")
        print(f"{split} : {len(rows)} photos regroupées ({pos[-1] / 1e9:.1f} Go)", flush=True)
    m = json.loads(meta.read_text(encoding="utf8"))
    return data, np.array(m["offsets"], np.int64), m["boxes"]


class Letters(Dataset):
    def __init__(self, split, rows, train, limit=None):
        self.data, self.offs, self.boxes = pack(split, rows)
        self.n = min(limit or len(self.boxes), len(self.boxes))
        self.train, self.mm = train, None

    def __len__(self):
        return self.n

    def __getitem__(self, i):
        if self.mm is None:
            self.mm = np.memmap(self.data, dtype=np.uint8, mode="r")
        im = Image.open(io.BytesIO(self.mm[self.offs[i]:self.offs[i + 1]].tobytes())).convert("L")
        boxes = [list(b) for b in self.boxes[i]]
        if self.train:
            rng = random.Random()
            # Cadrage variable : la lettre n'est jamais au même endroit dans la photo.
            W, H = im.size
            x0, y0 = rng.uniform(0, 0.12) * W, rng.uniform(0, 0.12) * H
            x1, y1 = W - rng.uniform(0, 0.12) * W, H - rng.uniform(0, 0.12) * H
            bx = [b for b in boxes]
            x0 = min(x0, min(b[0] for b in bx) - 5); y0 = min(y0, min(b[1] for b in bx) - 5)
            x1 = max(x1, max(b[2] for b in bx) + 5); y1 = max(y1, max(b[3] for b in bx) + 5)
            im = im.crop((round(x0), round(y0), round(x1), round(y1)))
            boxes = [[b[0] - x0, b[1] - y0, b[2] - x0, b[3] - y0] for b in boxes]
            if rng.random() < 0.3:
                im = im.filter(ImageFilter.GaussianBlur(rng.uniform(0.5, 2)))
        sx, sy = IW / im.width, IH / im.height
        a = 1 - np.asarray(im.resize((IW, IH), Image.BILINEAR), np.float32) / 255
        if self.train:
            a = a * random.uniform(0.6, 1.2) + random.uniform(-0.1, 0.1)
        return torch.from_numpy(a)[None], torch.from_numpy(target(boxes, sx, sy))[None]


def components(mask):
    """Zones coloriées connexes → boîtes (x0, y0, x1, y1) en coordonnées de la carte."""
    h, w = mask.shape
    seen = np.zeros_like(mask, bool)
    out = []
    for y in range(h):
        for x in range(w):
            if mask[y, x] and not seen[y, x]:
                stack, xs, ys = [(y, x)], [], []
                seen[y, x] = True
                while stack:
                    cy, cx = stack.pop(); xs.append(cx); ys.append(cy)
                    for ny, nx in ((cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)):
                        if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                            seen[ny, nx] = True; stack.append((ny, nx))
                if len(xs) >= 6:
                    out.append((min(xs), min(ys), max(xs) + 1, max(ys) + 1))
    return out


@torch.no_grad()
def evaluate(model, loader, dev):
    """Part des lignes de l'adresse retrouvées (recouvrement ≥ 50 %) et lignes en trop."""
    model.eval()
    found = total = extra = 0
    for x, y in loader:
        p = torch.sigmoid(model(x.to(dev)).float()).cpu().numpy()[:, 0] > 0.5
        for pm, ym in zip(p, y.numpy()[:, 0] > 0.5):
            pb, yb = components(pm), components(ym)
            total += len(yb)
            used = set()
            for b in yb:
                for j, q in enumerate(pb):
                    ix = max(0, min(b[2], q[2]) - max(b[0], q[0])) * max(0, min(b[3], q[3]) - max(b[1], q[1]))
                    un = (b[2] - b[0]) * (b[3] - b[1]) + (q[2] - q[0]) * (q[3] - q[1]) - ix
                    if j not in used and ix / un >= 0.5:
                        used.add(j); found += 1; break
            extra += len(pb) - len(used)
    model.train()
    return {"lines_found": found / max(1, total), "extra_per_letter": extra / max(1, len(loader.dataset))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=8)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--workers", type=int, default=10)
    a = ap.parse_args()
    tr, va, te = read_labels(OUT / "train"), read_labels(OUT / "val"), read_labels(OUT / "test-new-fonts")
    dev = "cuda"
    model = Detector().to(dev)
    print(f"repérage : {sum(p.numel() for p in model.parameters()) / 1e6:.2f} M paramètres · {len(tr)} lettres")
    dl = DataLoader(Letters("train", tr, True), batch_size=a.batch, shuffle=True, num_workers=a.workers, drop_last=True, persistent_workers=True)
    dv = DataLoader(Letters("val", va, False, 600), batch_size=32, num_workers=4)
    dt = DataLoader(Letters("test-new-fonts", te, False, 600), batch_size=32, num_workers=4)
    opt = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=2e-3, total_steps=a.epochs * len(dl), pct_start=0.1)
    best, hist = -1, []
    for ep in range(1, a.epochs + 1):
        t0, tot, k = time.time(), 0.0, 0
        for x, y in dl:
            x, y = x.to(dev, non_blocking=True), y.to(dev, non_blocking=True)
            with torch.autocast("cuda", dtype=torch.bfloat16):
                out = model(x)
            logit = out.float()
            prob = torch.sigmoid(logit)
            dice = 1 - (2 * (prob * y).sum() + 1) / (prob.sum() + y.sum() + 1)
            loss = F.binary_cross_entropy_with_logits(logit, y) + dice
            opt.zero_grad(set_to_none=True); loss.backward(); opt.step(); sched.step()
            tot += loss.item(); k += 1
        v, t = evaluate(model, dv, dev), evaluate(model, dt, dev)
        hist.append({"epoch": ep, "loss": tot / k, "val": v, "new_fonts": t})
        print(f"passage {ep} · perte {tot / k:.3f} · lignes retrouvées {v['lines_found']:.1%} (écritures jamais vues {t['lines_found']:.1%})"
              f" · en trop {v['extra_per_letter']:.2f}/lettre · {time.time() - t0:.0f} s", flush=True)
        score = v["lines_found"] + t["lines_found"] - 0.1 * (v["extra_per_letter"] + t["extra_per_letter"])
        if score > best:
            best = score
            torch.save(model.state_dict(), OUT / "models" / "detect.pt")
    (OUT / "models" / "detect-history.json").write_text(json.dumps(hist, indent=1), encoding="utf8")


if __name__ == "__main__":
    main()
