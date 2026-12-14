"""Entraîne le lecteur de lignes (CRNN + CTC) sur les enveloppes fabriquées.

  training/.venv/Scripts/python training/train_lines.py --epochs 12

Étapes : 1) découpe chaque ligne des enveloppes (une fois, gardé dans out/lines/),
         2) entraînement sur la carte graphique, avec des défauts ajoutés à chaque passage,
         3) mesure après chaque passage sur val (polices connues) et test-new-fonts (écritures jamais vues).
Le meilleur modèle est gardé dans out/models/lines.pt.
"""
import argparse
import io
import json
import math
import random
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image, ImageFilter
from torch.utils.data import DataLoader, Dataset

from common import CRNN, HEIGHT, clean, crop_line, decode_greedy, encode, read_labels, to_tensor

OUT = Path(__file__).resolve().parent / "out"


# ---------- 1) découpe des lignes ----------
def _crop_one(args):
    path, boxes, texts, dest, stem = args
    im = Image.open(path)
    res = []
    for i, (b, t) in enumerate(zip(boxes, texts)):
        t = clean(t)
        if not t:
            continue
        c = crop_line(im, b)
        k = 64 / max(1, c.height)                       # gardé à 64 px de haut : marge pour les déformations
        c = c.resize((max(8, round(c.width * k)), 64), Image.BILINEAR)
        name = f"{stem}_{i}.png"
        c.save(dest / name)
        res.append({"file": name, "text": t})
    return res


def prepare(split: str):
    dest = OUT / "lines" / split
    index = dest / "index.json"
    if index.exists():
        return json.loads(index.read_text(encoding="utf8"))
    dest.mkdir(parents=True, exist_ok=True)
    rows = read_labels(OUT / split)
    jobs = [(r["path"], r["boxes"], r["lines"], dest, r["path"].stem) for r in rows]
    items = []
    with ProcessPoolExecutor() as ex:
        for res in ex.map(_crop_one, jobs, chunksize=64):
            items.extend(res)
    index.write_text(json.dumps(items, ensure_ascii=False), encoding="utf8")
    print(f"{split} : {len(rows)} enveloppes → {len(items)} lignes")
    return items


def pack(split: str, items):
    """Toutes les lignes d'un jeu dans un seul fichier : lu d'un bloc puis gardé en mémoire par Windows,
    au lieu de 190 000 petits fichiers lus au hasard (trop lent sur disque dur)."""
    d = OUT / "lines"
    data, offs = d / f"{split}.bin", d / f"{split}.offsets.npy"
    if not offs.exists():
        pos = [0]
        with open(data, "wb") as f:
            for it in items:
                b = (d / split / it["file"]).read_bytes()
                f.write(b); pos.append(pos[-1] + len(b))
        np.save(offs, np.array(pos, np.int64))
        print(f"{split} : lignes regroupées ({pos[-1] / 1e9:.1f} Go)", flush=True)
    return data, np.load(offs)


# ---------- 2) données et défauts ajoutés ----------
def augment(img: Image.Image, rng: random.Random) -> Image.Image:
    w, h = img.size
    # Marge variable autour de la ligne (le repérage des lignes ne sera jamais parfait).
    m = h * 0.2
    l, t, r, b = (rng.uniform(-0.3, 0.9) * m for _ in range(4))
    img = img.crop((round(l), round(t), round(w - r), round(h - b)))
    if rng.random() < 0.5:
        img = img.rotate(rng.uniform(-2.5, 2.5), resample=Image.BILINEAR, expand=True, fillcolor=int(np.median(np.asarray(img))))
    img = img.resize((max(8, round(img.width * rng.uniform(0.8, 1.25))), img.height), Image.BILINEAR)   # écriture serrée ou large
    if rng.random() < 0.3:
        img = img.filter(ImageFilter.MinFilter(3) if rng.random() < 0.5 else ImageFilter.MaxFilter(3))  # trait épais ou fin
    if rng.random() < 0.3:
        img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.3, 1.3)))
    if rng.random() < 0.3:                                                  # basse résolution (lettre loin de la caméra)
        k = rng.uniform(0.35, 0.7)
        small = img.resize((max(4, round(img.width * k)), max(4, round(img.height * k))), Image.BILINEAR)
        img = small.resize(img.size, Image.BILINEAR)
    return img


class Lines(Dataset):
    def __init__(self, split, items, train):
        self.items, self.train = items, train
        self.data, self.offs = pack(split, items)
        self.mm = None

    def image(self, i):
        if self.mm is None:                                  # ouvert dans chaque processus de chargement
            self.mm = np.memmap(self.data, dtype=np.uint8, mode="r")
        return Image.open(io.BytesIO(self.mm[self.offs[i]:self.offs[i + 1]].tobytes())).convert("L")

    def __len__(self):
        return len(self.items)

    def __getitem__(self, i):
        it = self.items[i]
        img = self.image(i)
        if self.train:
            rng = random.Random()
            img = augment(img, rng)
        else:
            img = img.crop((round(img.height * 0.1), round(img.height * 0.1), img.width - round(img.height * 0.1), img.height - round(img.height * 0.1)))
        a = to_tensor(img)
        if self.train:
            a = a * random.uniform(0.6, 1.1) + random.uniform(-0.08, 0.08)        # contraste, luminosité
            a = a + np.random.normal(0, random.uniform(0, 0.06), a.shape).astype(np.float32)
        return torch.from_numpy(np.clip(a, -0.2, 1.2)), it["text"]


def collate(batch):
    W = -(-max(a.shape[1] for a, _ in batch) // 64) * 64      # largeurs arrondies : peu de formes différentes pour la carte
    x = torch.zeros(len(batch), 1, HEIGHT, W)
    for i, (a, _) in enumerate(batch):
        x[i, 0, :, :a.shape[1]] = a
    widths = torch.tensor([a.shape[1] for a, _ in batch])
    texts = [t for _, t in batch]
    return x, widths, texts


# ---------- 3) mesure ----------
def edit(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


@torch.no_grad()
def evaluate(model, loader, dev):
    model.eval()
    errs = chars = exact = n = 0
    for x, widths, texts in loader:
        with torch.autocast("cuda", dtype=torch.bfloat16):
            out = model(x.to(dev)).float()
        preds = [decode_greedy(out[:max(1, w // 4), i:i + 1])[0] for i, w in enumerate(widths.tolist())]   # sans le vide ajouté
        for p, t in zip(preds, texts):
            errs += edit(p, t); chars += len(t); exact += p == t; n += 1
    model.train()
    return {"cer": errs / max(1, chars), "line_ok": exact / max(1, n)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=12)
    ap.add_argument("--batch", type=int, default=96)
    ap.add_argument("--lr", type=float, default=1.5e-3)
    ap.add_argument("--workers", type=int, default=10)
    a = ap.parse_args()

    tr, va, te = prepare("train"), prepare("val"), prepare("test-new-fonts")
    dev = "cuda"
    torch.backends.cudnn.benchmark = False
    model = CRNN().to(dev)
    print(f"modèle : {sum(p.numel() for p in model.parameters()) / 1e6:.2f} M paramètres · {len(tr)} lignes d'entraînement")

    dl = DataLoader(Lines("train", tr, True), batch_size=a.batch, shuffle=True, num_workers=a.workers,
                    collate_fn=collate, persistent_workers=True, drop_last=True, pin_memory=True)
    dv = DataLoader(Lines("val", va, False), batch_size=128, num_workers=4, collate_fn=collate)
    dt = DataLoader(Lines("test-new-fonts", te, False), batch_size=128, num_workers=4, collate_fn=collate)

    opt = torch.optim.AdamW(model.parameters(), lr=a.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=a.lr, total_steps=a.epochs * len(dl), pct_start=0.1)
    ctc = torch.nn.CTCLoss(zero_infinity=True)
    (OUT / "models").mkdir(parents=True, exist_ok=True)
    best, history = math.inf, []
    for ep in range(1, a.epochs + 1):
        t0, tot, k = time.time(), 0.0, 0
        for x, widths, texts in dl:
            x = x.to(dev, non_blocking=True)
            targets = torch.tensor([c for t in texts for c in encode(t)], dtype=torch.long)
            tlen = torch.tensor([len(t) for t in texts], dtype=torch.long)
            with torch.autocast("cuda", dtype=torch.bfloat16):
                out = model(x)
            logp = F.log_softmax(out.float(), -1)
            ilen = torch.clamp(widths // 4, max=logp.shape[0])
            loss = ctc(logp, targets, ilen, tlen)
            opt.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5)
            opt.step(); sched.step()
            tot += loss.item(); k += 1
            if k % 400 == 0:
                print(f"  lot {k}/{len(dl)} · perte {tot / k:.3f} · {time.time() - t0:.0f} s", flush=True)
        v, t = evaluate(model, dv, dev), evaluate(model, dt, dev)
        history.append({"epoch": ep, "loss": tot / k, "val": v, "new_fonts": t, "s": round(time.time() - t0)})
        print(f"passage {ep:2d} · perte {tot / k:.3f} · polices connues : {v['cer']:.2%} d'erreurs, {v['line_ok']:.1%} lignes parfaites"
              f" · écritures jamais vues : {t['cer']:.2%}, {t['line_ok']:.1%} · {time.time() - t0:.0f} s", flush=True)
        torch.save(model.state_dict(), OUT / "models" / "lines-last.pt")
        score = v["cer"] + t["cer"]
        if score < best:
            best = score
            torch.save(model.state_dict(), OUT / "models" / "lines.pt")
    (OUT / "models" / "lines-history.json").write_text(json.dumps(history, indent=1), encoding="utf8")


if __name__ == "__main__":
    main()
