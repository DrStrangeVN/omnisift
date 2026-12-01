"""Local puzzle recognition with ddddocr; no external provider requests."""

from __future__ import annotations

import base64
import importlib
import io


def solve_puzzle(challenge: dict) -> dict:
    if challenge["type"] != "puzzle":
        raise ValueError("local_subtype_unsupported")
    try:
        ddddocr = importlib.import_module("ddddocr")
        Image = importlib.import_module("PIL.Image")
    except ImportError:
        raise ValueError("install_omnisift_captcha_local_extra") from None
    bg, piece = [base64.b64decode(x, validate=True) for x in challenge["images"]]
    background = Image.open(io.BytesIO(bg))
    original = Image.open(io.BytesIO(piece))
    if max(*background.size, *original.size) > 4096:
        raise ValueError("local_image_too_large")
    original = original.convert("RGBA")
    crop = original.getchannel("A").getbbox()
    if crop is None:
        raise ValueError("local_piece_empty")
    target = original.crop(crop)
    buf = io.BytesIO()
    target.save(buf, format="PNG")
    solver = ddddocr.DdddOcr(ocr=False, det=False, show_ad=False)
    result = solver.slide_match(buf.getvalue(), bg, simple_target=True)
    confidence = result.get("confidence")
    if not isinstance(confidence, (int, float)) or confidence < 0.7:
        raise ValueError("local_low_confidence")
    point = result.get("target")
    if not isinstance(point, list) or len(point) != 2:
        raise ValueError("local_result_schema_invalid")
    centre_x = float(point[0])
    if not 0 <= centre_x <= background.width:
        raise ValueError("local_result_out_of_bounds")
    return {
        "local_gap_proportion": centre_x / background.width,
        "piece_centre_proportion": (crop[0] + target.width / 2) / original.width,
        "confidence": float(confidence),
    }
