"""Outils partagés : jeu de caractères, découpe des lignes, modèle de lecture (CRNN + CTC)."""
import json
import unicodedata
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from PIL import Image

HEIGHT = 40          # hauteur d'une ligne donnée au modèle (pixels)
MAX_W = 800          # largeur maximale (une ligne plus longue est réduite)

# Tout ce qu'on peut trouver dans une adresse belge (français, néerlandais, allemand).
CHARSET = (" !\"&'()*+,-./0123456789:;?@ABCDEFGHIJKLMNOPQRSTUVWXYZ_abcdefghijklmnopqrstuvwxyz"
           "ÀÂÄÇÈÉÊËÎÏÔÖÙÛÜŸàâäçèéêëîïôöùûüÿßÆæŒœÑñÁáÍíÓóÚúÅåØø°")


def clean(text: str) -> str:
    """Texte d'étiquette ramené au jeu de caractères (caractères inconnus → sans accent, sinon retirés)."""
    out = []
    for ch in unicodedata.normalize("NFC", text):
        if ch in CHARSET:
            out.append(ch)
        else:
            base = unicodedata.normalize("NFD", ch)[0]
            if base in CHARSET:
                out.append(base)
            elif ch in "’‘`´":
                out.append("'")
            elif ch in "–—":
                out.append("-")
    return "".join(out)


def encode(text: str):
    return [CHARSET.index(c) + 1 for c in text]          # 0 = « blanc » du CTC


def decode_greedy(logits: torch.Tensor):
    """logits (T, B, C) → liste de textes (meilleur chemin, doublons et blancs retirés)."""
    best = logits.argmax(-1).T.cpu().numpy()
    texts = []
    for row in best:
        prev, s = 0, []
        for k in row:
            if k != prev and k != 0:
                s.append(CHARSET[k - 1])
            prev = k
        texts.append("".join(s))
    return texts


def crop_line(im: Image.Image, box, pad=0.25):
    """Découpe une ligne avec une marge (proportionnelle à sa hauteur), en niveaux de gris."""
    x0, y0, x1, y1 = box
    h = max(4, y1 - y0)
    m = int(h * pad)
    return im.convert("L").crop((max(0, x0 - m), max(0, y0 - m), min(im.width, x1 + m), min(im.height, y1 + m)))


def to_tensor(img: Image.Image) -> np.ndarray:
    """Image de ligne → tableau (H, W) float, hauteur HEIGHT, largeur proportionnelle (≤ MAX_W)."""
    w = max(8, min(MAX_W, round(img.width * HEIGHT / max(1, img.height))))
    a = np.asarray(img.resize((w, HEIGHT), Image.BILINEAR), np.float32) / 255.0
    return 1.0 - a                                          # encre = valeurs hautes, fond ≈ 0


class CRNN(nn.Module):
    """Couches de convolution (lisent la forme des lettres) puis LSTM bidirectionnel (lit la ligne dans les deux sens).
    Largeur divisée par 4 : une sortie tous les 4 pixels, assez pour des lettres de ~15 px."""

    def __init__(self, n_classes=len(CHARSET) + 1, hidden=192):
        super().__init__()

        def block(i, o, pool):
            return [nn.Conv2d(i, o, 3, padding=1, bias=False), nn.BatchNorm2d(o), nn.SiLU(), *([nn.MaxPool2d(pool)] if pool else [])]

        self.cnn = nn.Sequential(
            *block(1, 32, (2, 2)),          # 20 x W/2
            *block(32, 64, (2, 2)),         # 10 x W/4
            *block(64, 128, None),
            *block(128, 128, (2, 1)),       # 5 x W/4
            *block(128, 192, None),
            *block(192, 192, (5, 1)),       # 1 x W/4
            nn.Dropout(0.1),
        )
        self.rnn = nn.LSTM(192, hidden, num_layers=2, bidirectional=True, dropout=0.1)
        self.out = nn.Linear(hidden * 2, n_classes)

    def forward(self, x):                   # x (B, 1, H, W)
        f = self.cnn(x).squeeze(2)          # (B, C, T)
        f = f.permute(2, 0, 1)              # (T, B, C)
        f, _ = self.rnn(f)
        return self.out(f)                  # (T, B, classes)


def read_labels(folder: Path):
    """Toutes les étiquettes d'un dossier généré (labels.jsonl, éventuellement dans des sous-dossiers w0, w1…)."""
    rows = []
    for lab in sorted(folder.rglob("labels.jsonl")):
        for line in lab.read_text(encoding="utf8").splitlines():
            r = json.loads(line)
            r["path"] = lab.parent / "images" / r["file"]
            rows.append(r)
    return rows
