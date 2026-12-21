"""Integration tests for the FastAPI marketing decision-support backend."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.app.main import create_app


class BackendApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        db_path = Path(self.tmpdir.name) / "app_state.sqlite"
        self.app = create_app(
            dataset_dir=ROOT / "dataset",
            run_db_path=db_path,
            output_csv_path=ROOT / "output.csv",
        )
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_campaigns_overview_and_full_analysis_approval_journey(self) -> None:
        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["status"], "ok")

        overview = self.client.get("/api/overview")
        self.assertEqual(overview.status_code, 200)
        self.assertEqual(overview.json()["total_campaigns"], 30)
        self.assertEqual(overview.json()["total_scored_requests"], 500)

        campaigns = self.client.get("/api/campaigns")
        self.assertEqual(campaigns.status_code, 200)
        self.assertEqual(len(campaigns.json()["campaigns"]), 30)

        detail = self.client.get("/api/campaigns/campaign_02")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["campaign_id"], "campaign_02")

        run_resp = self.client.post(
            "/api/analysis/run",
            json={"case_id": "case_50", "require_secondary_interval_pass": False},
        )
        self.assertEqual(run_resp.status_code, 200)
        run_data = run_resp.json()
        run_id = run_data["run_id"]
        self.assertEqual(run_data["case_id"], "case_50")
        self.assertEqual(run_data["approval_state"], "PENDING_REVIEW")
        self.assertEqual(run_data["approvals"], [])

        fetched = self.client.get(f"/api/analysis/{run_id}")
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.json()["run_id"], run_id)
        self.assertTrue(fetched.json()["scope_directory"])

        evidence = self.client.get(f"/api/analysis/{run_id}/evidence")
        self.assertEqual(evidence.status_code, 200)
        self.assertTrue(evidence.json()["evidence_refs"])
        self.assertTrue(evidence.json()["decision_metrics"])

        creative = self.client.get(f"/api/analysis/{run_id}/creative")
        self.assertEqual(creative.status_code, 200)
        self.assertTrue(creative.json()["creative_analyses"])
        first_creative = creative.json()["creative_analyses"][0]
        self.assertTrue(first_creative["asset_media_urls"])
        media_resp = self.client.get(first_creative["asset_media_urls"][0])
        self.assertEqual(media_resp.status_code, 200)

        experiments = self.client.get(f"/api/analysis/{run_id}/experiments")
        self.assertEqual(experiments.status_code, 200)
        self.assertIn("comparisons", experiments.json())

        approval = self.client.post(
            "/api/approvals",
            json={
                "run_id": run_id,
                "decision": "APPROVED",
                "reviewer": "lead_strategist",
                "notes": "Verified evidence and secondary safety checks.",
            },
        )
        self.assertEqual(approval.status_code, 200)
        self.assertEqual(approval.json()["state"], "APPROVED")
        self.assertFalse(approval.json()["auto_spend_executed"])

        history = self.client.get(f"/api/approvals/{run_id}")
        self.assertEqual(history.status_code, 200)
        self.assertEqual(history.json()["approval_state"], "APPROVED")
        self.assertEqual(len(history.json()["approvals"]), 1)

    def test_unknown_campaign_and_media_errors_return_clean_http_codes(self) -> None:
        resp = self.client.get("/api/campaigns/campaign_999")
        self.assertEqual(resp.status_code, 404)
        bad_run = self.client.post("/api/analysis/run", json={"case_id": "case_missing"})
        self.assertEqual(bad_run.status_code, 404)


if __name__ == "__main__":
    unittest.main()
