"""Exporte les deux modèles en ONNX (lisibles par onnxruntime, sur le téléphone ou le PC) et vérifie l'export.

  training/.venv/Scripts/python training/export.py

Sortie : out/models/detect.onnx, out/models/lines.onnx, out/models/charset.json
"""
import json
from pathlib import Path

import numpy as np
import onnxruntime as ort
import torch

from common import CHARSET, CRNN, HEIGHT
from train_detect import IH, IW, Detector

M = Path(__file__).resolve().parent / "out" / "models"


def main():
    det = Detector().eval(); det.load_state_dict(torch.load(M / "detect.pt", map_location="cpu"))
    rec = CRNN().eval(); rec.load_state_dict(torch.load(M / "lines.pt", map_location="cpu"))
    x = torch.rand(1, 1, IH, IW)
    torch.onnx.export(det, x, M / "detect.onnx", input_names=["image"], output_names=["lines"], opset_version=17, dynamo=False)
    y = torch.rand(1, 1, HEIGHT, 320)
    torch.onnx.export(rec, y, M / "lines.onnx", input_names=["line"], output_names=["logits"], opset_version=17, dynamo=False,
                      dynamic_axes={"line": {0: "batch", 3: "width"}, "logits": {0: "time", 1: "batch"}})
    (M / "charset.json").write_text(json.dumps({"charset": CHARSET, "height": HEIGHT, "detect": [IW, IH]}, ensure_ascii=False), encoding="utf8")
    for name, model, inp in (("detect", det, x), ("lines", rec, torch.rand(1, 1, HEIGHT, 517))):
        s = ort.InferenceSession(str(M / f"{name}.onnx"), providers=["CPUExecutionProvider"])
        got = s.run(None, {s.get_inputs()[0].name: inp.numpy()})[0]
        with torch.no_grad():
            ref = model(inp).numpy()
        print(f"{name}.onnx : {(M / f'{name}.onnx').stat().st_size / 1e6:.1f} Mo · écart avec PyTorch {np.abs(got - ref).max():.1e}")


if __name__ == "__main__":
    main()
