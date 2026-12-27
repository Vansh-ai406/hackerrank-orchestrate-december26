"""Tests for multimodal creative intelligence, caching, OCR validation, and error fallbacks."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "code"))

from agent import CampaignAgent, EvidenceStore
from creative import (
    AssetCache,
    OCREngine,
    OCRResult,
    VisionClient,
    analyze_image_asset,
    analyze_video_asset,
    validate_creative_asset,
)


def _sample_jpeg_bytes(color: tuple[int, int, int] = (20, 20, 20)) -> bytes:
    image = Image.new("RGB", (64, 64), color)
    buf = io.BytesIO()
    image.save(buf, format="JPEG")
    return buf.getvalue()


class CreativeIntelligenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = EvidenceStore(ROOT / "dataset")
        cls.agent = CampaignAgent(cls.store, use_model=False)

    def test_missing_and_corrupt_assets_fail_safely_with_review_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            missing = analyze_image_asset(
                tmp / "missing.jpg", asset_id="a1", dataset_root=tmp
            )
            self.assertEqual(missing["analysis_status"], "missing")
            self.assertTrue(missing["review_required"])

            corrupt_path = tmp / "corrupt.jpg"
            corrupt_path.write_bytes(b"not-a-valid-jpeg")
            corrupt = analyze_image_asset(
                corrupt_path, asset_id="a2", dataset_root=tmp
            )
            self.assertEqual(corrupt["analysis_status"], "corrupt")
            self.assertTrue(corrupt["review_required"])

            traversal = analyze_image_asset(
                tmp.parent / "escape.jpg", asset_id="a3", dataset_root=tmp
            )
            self.assertEqual(traversal["analysis_status"], "invalid_path")
            self.assertTrue(traversal["review_required"])

    def test_vision_endpoint_failure_falls_back_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            img_path = tmp / "valid.jpg"
            img_path.write_bytes(_sample_jpeg_bytes((10, 10, 10)))
            client = VisionClient(
                endpoint="http://127.0.0.1:9/unreachable",
                model="mock-vision",
                provider="test",
                timeout_seconds=1,
            )
            result = analyze_image_asset(
                img_path, asset_id="a4", dataset_root=tmp, vision_client=client
            )
            self.assertEqual(result["analysis_status"], "completed")
            self.assertEqual(result["vision_status"], "error")
            self.assertEqual(result["appearance"]["tone"], "dark")

    def test_asset_cache_reuses_analysis_by_checksum_and_model_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            img_path = tmp / "cached.jpg"
            img_path.write_bytes(_sample_jpeg_bytes((220, 220, 220)))
            cache = AssetCache(cache_path=tmp / "cache.json")
            mock_vision = {
                "status": "completed",
                "observations": [{"type": "product_visibility", "value": "visible", "confidence": 0.9}],
                "warnings": [],
                "offer_mismatch": False,
                "model_usage": {"provider": "test", "name": "v1", "calls": 1, "input_tokens": 10, "output_tokens": 5, "estimated_cost_usd": 0.0},
            }
            client = VisionClient(endpoint="https://example.invalid", model="v1", provider="test")
            with patch.object(client, "analyze_image", return_value=mock_vision) as mocked:
                first = analyze_image_asset(
                    img_path, asset_id="a5", dataset_root=tmp, cache=cache, vision_client=client
                )
                second = analyze_image_asset(
                    img_path, asset_id="a5", dataset_root=tmp, cache=cache, vision_client=client
                )
            self.assertEqual(mocked.call_count, 1)
            self.assertEqual(first["sha256"], second["sha256"])
            self.assertGreaterEqual(cache.hits, 1)

    def test_ocr_cta_mismatch_and_regulated_claim_require_human_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            img_path = tmp / "promo.jpg"
            img_path.write_bytes(_sample_jpeg_bytes((15, 15, 15)))
            ocr = OCREngine()
            fake_ocr = OCRResult(
                texts=["100% guaranteed cure", "Learn More"],
                cta_candidates=["learn more"],
                promotional_claims=["100% guaranteed"],
                engine="mock",
                status="completed",
            )
            with patch.object(ocr, "extract_from_image_bytes", return_value=fake_ocr):
                analysis = analyze_image_asset(
                    img_path, asset_id="a6", dataset_root=tmp, ocr_engine=ocr
                )
            validation = validate_creative_asset(
                {"ad_id": "ad_x", "cta": "Shop Now"},
                analysis,
                required_cta="Shop Now",
            )
            self.assertTrue(validation["review_required"])
            self.assertTrue(validation["human_authorization_required"])
            self.assertFalse(validation["causal_attribution_supported"])

    def test_video_analysis_preserves_timestamps_and_handles_missing_decoder(self) -> None:
        mp4_ad = next(
            ad
            for ad in self.store.tables["ads"]
            if (ad.get("media_path") or "").endswith(".mp4")
        )
        report = self.agent.analyze_creative_for_ad(
            mp4_ad,
            segment_metrics=[
                {
                    "segment_report_id": "seg_1",
                    "segment_start_ms": 2000,
                    "segment_end_ms": 6000,
                    "playbacks_at_start": 100,
                    "cta_clicks": 12,
                }
            ],
        )
        asset = report["assets"][0]
        self.assertGreater(asset["duration_seconds"], 0)
        self.assertTrue(asset["sampled_timestamps_ms"])
        self.assertEqual(asset["segment_metrics"][0]["segment_start_ms"], 2000)

        missing_video = analyze_video_asset(
            ROOT / "dataset" / "media" / "nonexistent.mp4",
            asset_id="v_missing",
            dataset_root=ROOT / "dataset",
        )
        self.assertEqual(missing_video["analysis_status"], "missing")
        self.assertTrue(missing_video["review_required"])

    def test_real_ocr_extracts_text_from_dataset_creative(self) -> None:
        ad_01 = self.store.ads_by_id["ad_01"]
        report = self.agent.analyze_creative_for_ad(ad_01)
        asset = report["assets"][0]
        if sys.platform == "win32":
            self.assertEqual(asset["ocr_details"]["engine"], "windows_winrt")
            self.assertEqual(asset["ocr_details"]["status"], "completed")
            self.assertTrue(
                any("anchoring" in t.casefold() for t in asset["ocr_text"])
            )
            self.assertFalse(report["validation"]["review_required"])

    def test_linux_ocr_and_ffmpeg_guards_and_timeouts(self) -> None:
        import subprocess
        from creative.video_analyzer import _sample_frames_with_ffmpeg

        with patch("creative.ocr_engine.sys.platform", "linux"), patch(
            "creative.ocr_engine.shutil.which", return_value=None
        ):
            engine = OCREngine(preferred_backend="pytesseract")
            self.assertIsNone(engine.available_backend())

        with patch("creative.video_analyzer.shutil.which", return_value="/usr/bin/ffmpeg"), patch(
            "creative.video_analyzer.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="ffmpeg", timeout=20),
        ):
            frames = _sample_frames_with_ffmpeg(Path("dummy.mp4"), [0, 1000])
            self.assertEqual(frames, [])


if __name__ == "__main__":
    unittest.main()
