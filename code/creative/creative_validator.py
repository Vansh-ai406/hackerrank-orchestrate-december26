"""Validation and human-review gating for multimodal creative intelligence."""

from __future__ import annotations

import re
from typing import Any


def validate_creative_asset(
    ad: dict[str, Any],
    analysis: dict[str, Any] | None,
    active_limits: list[dict[str, Any]] | None = None,
    required_cta: str | None = None,
    ab_test_evidence: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate creative evidence against signed rules, OCR/vision observations, and A/B attribution."""
    warnings: list[str] = []
    review_reasons: list[str] = []
    checks: list[dict[str, Any]] = []

    if analysis is None:
        return {
            "ad_id": ad.get("ad_id"),
            "status": "no_media_asset",
            "checks": [],
            "warnings": ["Ad has no local visual media file attached."],
            "review_required": False,
            "review_reasons": [],
            "causal_attribution_supported": False,
        }

    warnings.extend(analysis.get("warnings") or [])
    review_reasons.extend(analysis.get("review_reasons") or [])

    status = analysis.get("analysis_status", "unknown")
    if status in {"missing", "corrupt", "invalid_path", "unsupported_type"}:
        checks.append({"check": "asset_integrity", "passed": False, "detail": status})
    else:
        checks.append({"check": "asset_integrity", "passed": True, "detail": status})

    ocr_texts = [text.casefold() for text in (analysis.get("ocr_text") or [])]
    joined_ocr = " ".join(ocr_texts)
    if required_cta and ocr_texts:
        cta_found = required_cta.strip().casefold() in joined_ocr
        checks.append(
            {
                "check": "ocr_cta_consistency",
                "passed": cta_found,
                "expected_cta": required_cta,
            }
        )
        if not cta_found:
            review_reasons.append(
                f"OCR text was extracted but did not match required CTA '{required_cta}'."
            )
    elif ocr_texts:
        copy_words = {
            w
            for w in re.findall(r"[a-z0-9]{4,}", (ad.get("ad_copy") or "").casefold())
        }
        ocr_words = set(re.findall(r"[a-z0-9]{4,}", joined_ocr))
        overlap = sorted(copy_words & ocr_words)
        checks.append(
            {
                "check": "ocr_copy_alignment",
                "passed": bool(overlap) or not copy_words,
                "matched_keywords": overlap[:8],
            }
        )

    for limit in active_limits or []:
        reason = limit.get("reason") or ""
        if "apply the limit to the footage that actually played" in reason.casefold():
            checks.append(
                {
                    "check": "video_playback_scene_confirmation",
                    "passed": False,
                    "limit_id": limit.get("limit_id"),
                }
            )
            review_reasons.append(
                "Signed handoff requires verifying which scene appeared in actually played footage."
            )
        tone_match = re.search(
            r"\b(?:only approved|reserved for|version cleared|cleared for)\b[^.]*?\b(dark|light)\b",
            reason,
            re.I,
        )
        if tone_match and analysis.get("appearance"):
            expected_tone = tone_match.group(1).lower()
            actual_tone = analysis["appearance"].get("tone")
            tone_ok = actual_tone == expected_tone
            checks.append(
                {
                    "check": "signed_visual_tone",
                    "passed": tone_ok,
                    "expected": expected_tone,
                    "actual": actual_tone,
                }
            )
            if not tone_ok:
                review_reasons.append(
                    f"Visual tone '{actual_tone}' did not verify signed requirement '{expected_tone}'."
                )

    isolated_tests = [
        comp
        for comp in (ab_test_evidence or [])
        if comp.get("status") == "analyzed"
        and len(comp.get("varied") or []) == 1
    ]
    causal_supported = bool(isolated_tests)
    if not causal_supported:
        warnings.append(
            "Creative performance must not be causally credited to visual features without an isolating A/B experiment."
        )

    dedup_reasons = list(dict.fromkeys(review_reasons))
    dedup_warnings = list(dict.fromkeys(warnings))
    return {
        "ad_id": ad.get("ad_id"),
        "asset_id": analysis.get("asset_id"),
        "sha256": analysis.get("sha256"),
        "status": status,
        "checks": checks,
        "warnings": dedup_warnings,
        "review_required": bool(dedup_reasons),
        "review_reasons": dedup_reasons,
        "causal_attribution_supported": causal_supported,
        "human_authorization_required": True,
    }
