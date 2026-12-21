"""Tests for Stage 7 production reliability, RBAC security, rate limiting, audit, and monitoring."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "code"))

from backend.app.main import create_app
from operations.audit import build_audit_record
from operations.health import check_system_health
from operations.logging_config import redact_secrets
from operations.preflight import run_preflight
from operations.settings import AppSettings


class OperationsSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "app_state.sqlite"
        self.settings = AppSettings(
            environment="test",
            auth_required=True,
            api_keys_by_token={
                "viewer-secret": "viewer",
                "analyst-secret": "analyst",
                "approver-secret": "approver",
            },
            rate_limit_per_minute=20,
        )
        self.app = create_app(
            dataset_dir=ROOT / "dataset",
            run_db_path=self.db_path,
            output_csv_path=ROOT / "output.csv",
            settings=self.settings,
        )
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_secret_redaction_and_audit_record(self) -> None:
        redacted = redact_secrets(
            {"api_key": "sk-12345", "Authorization": "Bearer abc.def", "nested": {"token": "xyz"}}
        )
        self.assertEqual(redacted["api_key"], "***REDACTED***")
        self.assertEqual(redacted["Authorization"], "***REDACTED***")
        self.assertEqual(redacted["nested"]["token"], "***REDACTED***")

        audit = build_audit_record(
            run_id="run_1",
            case_id="case_50",
            dataset_checksum="abc123",
            config_version="v2",
            evidence_record_ids=["case_50", "ad_01"],
            optimizer_version="scipy.linprog",
            model_usage=None,
            allocations=[],
        )
        self.assertFalse(audit["auto_spend_executed"])
        self.assertEqual(audit["approval_status"], "PENDING_REVIEW")

    def test_health_and_readiness_checks(self) -> None:
        healthy = check_system_health(ROOT / "dataset", self.db_path)
        self.assertTrue(healthy["healthy"])
        self.assertEqual(healthy["status"], "ready")

        missing = check_system_health(Path(self.tmpdir.name) / "missing_dataset")
        self.assertFalse(missing["healthy"])
        self.assertEqual(missing["status"], "degraded")

        ready_resp = self.client.get("/ready")
        self.assertEqual(ready_resp.status_code, 200)
        self.assertEqual(ready_resp.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(ready_resp.headers["X-Frame-Options"], "DENY")

    def test_rbac_auth_and_approval_state_machine(self) -> None:
        # Missing auth
        self.assertEqual(self.client.get("/api/campaigns").status_code, 401)
        # Bad auth
        self.assertEqual(
            self.client.get("/api/campaigns", headers={"X-API-Key": "wrong"}).status_code,
            403,
        )
        # Viewer can read, cannot analyze
        self.assertEqual(
            self.client.get("/api/campaigns", headers={"X-API-Key": "viewer-secret"}).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/api/analysis/run",
                json={"case_id": "case_50"},
                headers={"X-API-Key": "viewer-secret"},
            ).status_code,
            403,
        )
        # Analyst can analyze, cannot approve
        run_resp = self.client.post(
            "/api/analysis/run",
            json={"case_id": "case_50"},
            headers={"X-API-Key": "analyst-secret"},
        )
        self.assertEqual(run_resp.status_code, 200)
        run_id = run_resp.json()["run_id"]
        self.assertEqual(
            self.client.post(
                "/api/approvals",
                json={"run_id": run_id, "decision": "APPROVED", "reviewer": "a", "notes": "ok"},
                headers={"X-API-Key": "analyst-secret"},
            ).status_code,
            403,
        )
        # Approver can approve
        apr_resp = self.client.post(
            "/api/approvals",
            json={"run_id": run_id, "decision": "APPROVED", "reviewer": "lead", "notes": "ok"},
            headers={"X-API-Key": "approver-secret"},
        )
        self.assertEqual(apr_resp.status_code, 200)
        # Invalid direct transition APPROVED -> REJECTED rejected with 409
        bad_trans = self.client.post(
            "/api/approvals",
            json={"run_id": run_id, "decision": "REJECTED", "reviewer": "lead", "notes": "no"},
            headers={"X-API-Key": "approver-secret"},
        )
        self.assertEqual(bad_trans.status_code, 409)

        # Metrics reflect run
        metrics = self.client.get("/api/metrics", headers={"X-API-Key": "viewer-secret"})
        self.assertEqual(metrics.status_code, 200)
        self.assertGreaterEqual(metrics.json()["analyses_total"], 1)

    def test_rate_limiter_enforces_threshold(self) -> None:
        tight_settings = AppSettings(
            environment="test",
            auth_required=False,
            rate_limit_per_minute=2,
        )
        tight_app = create_app(
            dataset_dir=ROOT / "dataset",
            run_db_path=Path(self.tmpdir.name) / "tight.sqlite",
            output_csv_path=ROOT / "output.csv",
            settings=tight_settings,
        )
        tight_client = TestClient(tight_app)
        self.assertEqual(tight_client.get("/api/overview").status_code, 200)
        self.assertEqual(tight_client.get("/api/overview").status_code, 200)
        self.assertEqual(tight_client.get("/api/overview").status_code, 429)

    def test_deployment_preflight_and_nginx_proxy(self) -> None:
        report = run_preflight(ROOT)
        self.assertTrue(report["ready"])
        self.assertEqual(report["missing_deployment_files"], [])
        nginx_conf = (ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
        self.assertIn("proxy_pass http://backend:8000/api/", nginx_conf)


if __name__ == "__main__":
    unittest.main()
