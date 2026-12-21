"""Image creative inspection combining Pillow visual checks, OCR, caching, and optional vision AI."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from creative.asset_cache import AssetCache
from creative.ocr_engine import OCREngine
from creative.vision_client import VisionClient


ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def _safe_resolve(path: Path, dataset_root: Path | None) -> Path:
    resolved = path.resolve()
    if dataset_root is not None:
        root_resolved = dataset_root.resolve()
        try:
            resolved.relative_to(root_resolved)
        except ValueError as error:
            raise ValueError(
                f"Creative asset path escapes allowed dataset root: {path}"
            ) from error
    return resolved


def _extract_pillow_features(data: bytes) -> dict[str, Any]:
    with Image.open(io.BytesIO(data)) as source:
        image = source.convert("RGB")
        width_px, height_px = image.size
        thumb = image.copy()
        thumb.thumbnail((96, 96))
        pixels = list(thumb.getdata())

    foreground_luminance = [
        (299 * r + 587 * g + 114 * b) // 1000
        for r, g, b in pixels
        if min(r, g, b) < 248
    ]
    if not foreground_luminance:
        return {
            "width_px": width_px,
            "height_px": height_px,
            "tone": "unclear",
            "dark_share": 0.0,
            "light_share": 0.0,
            "foreground_median_luminance": None,
        }
    foreground_luminance.sort()
    count = len(foreground_luminance)
    dark_share = round(sum(v < 100 for v in foreground_luminance) / count, 3)
    light_share = round(sum(v >= 180 for v in foreground_luminance) / count, 3)
    tone = "dark" if dark_share >= 0.6 else "light" if light_share >= 0.6 else "unclear"
    return {
        "width_px": width_px,
        "height_px": height_px,
        "tone": tone,
        "dark_share": dark_share,
        "light_share": light_share,
        "foreground_median_luminance": foreground_luminance[count // 2],
    }


def analyze_image_asset(
    path: Path,
    asset_id: str,
    dataset_root: Path | None = None,
    cache: AssetCache | None = None,
    ocr_engine: OCREngine | None = None,
    vision_client: VisionClient | None = None,
    campaign_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Safely analyze an image creative asset and return structured observations."""
    warnings: list[str] = []
    review_reasons: list[str] = []
    try:
        safe_path = _safe_resolve(path, dataset_root)
    except ValueError as error:
        return {
            "asset_id": asset_id,
            "path": str(path),
            "analysis_status": "invalid_path",
            "sha256": None,
            "observations": [],
            "ocr_text": [],
            "warnings": [str(error)],
            "review_required": True,
            "review_reasons": ["Asset path failed security boundary validation."],
        }

    if not safe_path.is_file():
        return {
            "asset_id": asset_id,
            "path": str(path),
            "analysis_status": "missing",
            "sha256": None,
            "observations": [],
            "ocr_text": [],
            "warnings": [f"Creative image file not found: {safe_path}"],
            "review_required": True,
            "review_reasons": ["Referenced creative image file is missing."],
        }

    suffix = safe_path.suffix.lower()
    if suffix not in ALLOWED_IMAGE_EXTENSIONS:
        return {
            "asset_id": asset_id,
            "path": str(path),
            "analysis_status": "unsupported_type",
            "sha256": None,
            "observations": [],
            "ocr_text": [],
            "warnings": [f"Unsupported creative image file type: {suffix or 'unknown'}"],
            "review_required": True,
            "review_reasons": ["Creative image extension is not supported."],
        }

    data = safe_path.read_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    display_path = (
        safe_path.relative_to(dataset_root.resolve()).as_posix()
        if dataset_root is not None
        else str(path)
    )

    client = vision_client or VisionClient()
    full_cached = (
        cache.get(sha256, client.model_version, "image_full_v1") if cache else None
    )
    if full_cached is not None:
        return {**full_cached, "asset_id": asset_id, "path": display_path}

    try:
        visual_stats = _extract_pillow_features(data)
    except (OSError, ValueError, UnidentifiedImageError) as error:
        return {
            "asset_id": asset_id,
            "path": str(path),
            "analysis_status": "corrupt",
            "sha256": sha256,
            "observations": [],
            "ocr_text": [],
            "warnings": [f"Corrupt or unreadable image asset: {error}"],
            "review_required": True,
            "review_reasons": ["Image asset could not be decoded."],
        }

    width_px = visual_stats["width_px"]
    height_px = visual_stats["height_px"]
    ratio = width_px / max(height_px, 1)
    aspect_label = (
        "square_1_1"
        if 0.9 <= ratio <= 1.1
        else "portrait_vertical"
        if ratio < 0.9
        else "landscape_horizontal"
    )
    observations: list[dict[str, Any]] = [
        {
            "type": "foreground_tone",
            "value": visual_stats["tone"],
            "confidence": round(
                max(visual_stats["dark_share"], visual_stats["light_share"]), 3
            ),
            "source": "pillow_pixel_luminance",
        },
        {
            "type": "image_dimensions",
            "value": f"{width_px}x{height_px} ({aspect_label})",
            "confidence": 1.0,
            "source": "pillow_header",
        },
    ]

    ocr = ocr_engine or OCREngine()
    ocr_cached = cache.get(sha256, "ocr-v1", "ocr") if cache else None
    if ocr_cached is None:
        ocr_result = ocr.extract_from_image_bytes(data).to_dict()
        if cache and ocr_result["status"] == "completed":
            cache.set(sha256, "ocr-v1", "ocr", ocr_result)
    else:
        ocr_result = ocr_cached
    warnings.extend(ocr_result.get("warnings") or [])
    if ocr_result.get("promotional_claims"):
        review_reasons.append(
            "OCR detected promotional/regulated claim text requiring human verification."
        )

    vision_cached = (
        cache.get(sha256, client.model_version, "image_vision") if cache else None
    )
    if vision_cached is None:
        mime = "image/png" if suffix == ".png" else "image/webp" if suffix == ".webp" else "image/jpeg"
        vision_result = client.analyze_image(data, mime_type=mime, campaign_context=campaign_context)
        if cache and vision_result.get("status") == "completed":
            cache.set(sha256, client.model_version, "image_vision", vision_result)
    else:
        vision_result = vision_cached

    observations.extend(vision_result.get("observations") or [])
    warnings.extend(vision_result.get("warnings") or [])
    if vision_result.get("offer_mismatch"):
        review_reasons.append("Vision analysis flagged a potential offer mismatch.")

    result = {
        "asset_id": asset_id,
        "path": display_path,
        "sha256": sha256,
        "bytes_read": len(data),
        "dimensions_px": [visual_stats["width_px"], visual_stats["height_px"]],
        "appearance": {
            "tone": visual_stats["tone"],
            "dark_share": visual_stats["dark_share"],
            "light_share": visual_stats["light_share"],
            "foreground_median_luminance": visual_stats["foreground_median_luminance"],
        },
        "analysis_status": "completed",
        "observations": observations,
        "ocr_text": list(ocr_result.get("texts") or []),
        "ocr_details": ocr_result,
        "vision_status": vision_result.get("status", "unavailable"),
        "model_usage": vision_result.get("model_usage"),
        "warnings": warnings,
        "review_required": bool(review_reasons),
        "review_reasons": review_reasons,
    }
    if cache is not None and ocr_engine is None and vision_result.get("status") != "error":
        cache.set(sha256, client.model_version, "image_full_v1", result)
    return result
