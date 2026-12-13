#!/usr/bin/env python3
"""OCR helper (run with /workspace/ocr-venv/bin/python): prints JSON [[x, y, w, h, text], ...] for a PNG page.
Used by inperson.py for Hernando: the clerk's foreclosure sale lists are SCANNED PDFs (no text layer)."""
import json, sys
from rapidocr_onnxruntime import RapidOCR
res, _ = RapidOCR()(sys.argv[1])
out = []
for box, text, conf in (res or []):
    xs = [p[0] for p in box]; ys = [p[1] for p in box]
    out.append([round(min(xs)), round(min(ys)), round(max(xs) - min(xs)), round(max(ys) - min(ys)), text])
print(json.dumps(out))
