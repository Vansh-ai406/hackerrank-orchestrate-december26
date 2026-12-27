"""Tests for Stage 7 production reliability, RBAC security, rate limiting, audit, and monitoring."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
        self.assertIn("listen 8080;", nginx_conf)
        self.assertIn("proxy_pass http://backend:8000/api/", nginx_conf)
        self.assertIn("Content-Security-Policy", nginx_conf)
        backend_df = (ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("tesseract-ocr", backend_df)
        self.assertIn("ffmpeg", backend_df)
        self.assertIn("USER appuser", backend_df)
        self.assertIn("chmod -R a-w /app/dataset", backend_df)
        self.assertNotIn("--forwarded-allow-ips=*", backend_df)
        compose_yml = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertNotIn('"8000:8000"', compose_yml)
        self.assertIn('expose:', compose_yml)

    def test_production_fail_closed_when_keys_missing_or_wildcard_cors(self) -> None:
        from operations.settings import load_settings

        with patch.dict(
            os.environ,
            {
                "CAMPAIGN_ENV": "production",
                "CAMPAIGN_AUTH_REQUIRED": "false",
                "CAMPAIGN_API_KEYS": "",
                "CAMPAIGN_ALLOW_INSECURE_DEV_AUTH": "false",
            },
            clear=False,
        ):
            cfg = load_settings()
            self.assertTrue(cfg.auth_required)
            with self.assertRaises(RuntimeError):
                create_app(
                    dataset_dir=ROOT / "dataset",
                    run_db_path=self.db_path,
                    output_csv_path=ROOT / "output.csv",
                    settings=cfg,
                )

        wildcard_prod = AppSettings(
            environment="production",
            auth_required=True,
            api_keys_by_token={"admin-secret": "admin"},
            cors_allowed_origins=("*",),
        )
        with self.assertRaises(RuntimeError):
            create_app(
                dataset_dir=ROOT / "dataset",
                run_db_path=self.db_path,
                output_csv_path=ROOT / "output.csv",
                settings=wildcard_prod,
            )

    def test_cookie_session_csrf_revocation_rbac_and_media_protection(self) -> None:
        # Unauthenticated media/overview rejected
        self.assertEqual(self.client.get("/api/media/ad_01").status_code, 401)
        session = self.client.get("/api/auth/session")
        self.assertEqual(session.status_code, 200)
        self.assertEqual(
            session.json(),
            {"auth_required": True, "authenticated": False, "role": None},
        )

        # Invalid login rejected
        self.assertEqual(
            self.client.post("/api/auth/login", json={"api_key": "bad-token"}).status_code,
            403,
        )

        # Viewer session via HttpOnly cookie grants read/media but blocks analysis
        login_v = self.client.post("/api/auth/login", json={"api_key": "viewer-secret"})
        self.assertEqual(login_v.status_code, 200)
        self.assertEqual(login_v.json()["role"], "viewer")
        self.assertIn("HttpOnly", login_v.headers.get("set-cookie", ""))
        csrf_v = self.client.cookies.get("campaign_csrf")
        self.assertTrue(csrf_v)
        self.assertEqual(self.client.get("/api/overview").status_code, 200)
        self.assertEqual(self.client.get("/api/media/ad_01").status_code, 200)
        # Missing CSRF token on cookie mutation -> 403 CSRF error even before/at role check
        self.assertEqual(
            self.client.post("/api/analysis/run", json={"case_id": "case_50"}).status_code,
            403,
        )
        # With valid CSRF token -> Viewer still blocked by RBAC (403)
        self.assertEqual(
            self.client.post(
                "/api/analysis/run",
                json={"case_id": "case_50"},
                headers={"X-CSRF-Token": csrf_v},
            ).status_code,
            403,
        )

        # Upgrade session to analyst via login -> missing CSRF blocked, mismatched Origin blocked, valid succeeds
        login_a = self.client.post("/api/auth/login", json={"api_key": "analyst-secret"})
        self.assertEqual(login_a.status_code, 200)
        csrf_a = self.client.cookies.get("campaign_csrf")
        self.assertEqual(
            self.client.post("/api/analysis/run", json={"case_id": "case_50"}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                "/api/analysis/run",
                json={"case_id": "case_50"},
                headers={"X-CSRF-Token": csrf_a, "Origin": "https://attacker.invalid"},
            ).status_code,
            403,
        )
        run_resp = self.client.post(
            "/api/analysis/run",
            json={"case_id": "case_50"},
            headers={"X-CSRF-Token": csrf_a},
        )
        self.assertEqual(run_resp.status_code, 200)
        run_id = run_resp.json()["run_id"]
        self.assertEqual(
            self.client.post(
                "/api/approvals",
                json={"run_id": run_id, "decision": "APPROVED", "reviewer": "a", "notes": "ok"},
                headers={"X-CSRF-Token": csrf_a},
            ).status_code,
            403,
        )

        # Upgrade session to approver -> can approve
        login_p = self.client.post("/api/auth/login", json={"api_key": "approver-secret"})
        self.assertEqual(login_p.status_code, 200)
        csrf_p = self.client.cookies.get("campaign_csrf")
        captured_session_cookie = self.client.cookies.get("campaign_session")
        self.assertTrue(captured_session_cookie)
        self.assertEqual(
            self.client.post(
                "/api/approvals",
                json={"run_id": run_id, "decision": "APPROVED", "reviewer": "lead", "notes": "ok"},
                headers={"X-CSRF-Token": csrf_p},
            ).status_code,
            200,
        )

        # Logout revokes session on server AND prevents replay of captured cookie
        logout = self.client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf_p})
        self.assertEqual(logout.status_code, 200)
        self.assertFalse(logout.json()["authenticated"])
        self.assertEqual(self.client.get("/api/media/ad_01").status_code, 401)
        self.assertEqual(
            self.client.get(
                "/api/media/ad_01",
                cookies={"campaign_session": captured_session_cookie},
            ).status_code,
            401,
        )

    def test_login_brute_force_and_expired_cookie_rejected(self) -> None:
        from backend.app.security.auth import issue_session_cookie_value, get_session_secret

        bf_settings = AppSettings(
            environment="test",
            auth_required=True,
            api_keys_by_token={"viewer-secret": "viewer"},
            login_max_attempts_per_window=3,
            login_window_seconds=300,
        )
        bf_app = create_app(
            dataset_dir=ROOT / "dataset",
            run_db_path=Path(self.tmpdir.name) / "bf.sqlite",
            output_csv_path=ROOT / "output.csv",
            settings=bf_settings,
        )
        bf_client = TestClient(bf_app, client=("198.51.100.42", 50000))
        for _ in range(3):
            self.assertEqual(
                bf_client.post("/api/auth/login", json={"api_key": "wrong"}).status_code,
                403,
            )
        locked = bf_client.post("/api/auth/login", json={"api_key": "viewer-secret"})
        self.assertEqual(locked.status_code, 429)
        self.assertEqual(locked.headers.get("Retry-After"), "300")

        # Tampered or expired cookie returns 401
        valid_cookie = issue_session_cookie_value("viewer", get_session_secret(bf_settings), ttl_seconds=60)
        tampered = valid_cookie[:-1] + ("0" if valid_cookie[-1] != "0" else "1")
        self.assertEqual(
            bf_client.get("/api/overview", cookies={"campaign_session": tampered}).status_code,
            401,
        )

    def test_sanitized_ready_admin_health_and_anti_spoof_proxy_rate_limit(self) -> None:
        prod_settings = AppSettings(
            environment="production",
            auth_required=True,
            api_keys_by_token={"viewer-secret": "viewer", "admin-secret": "admin"},
            cookie_secure=False,
            trust_proxy_headers=True,
            rate_limit_per_minute=2,
        )
        prod_app = create_app(
            dataset_dir=ROOT / "dataset",
            run_db_path=self.db_path,
            output_csv_path=ROOT / "output.csv",
            settings=prod_settings,
        )
        # Simulated requests arriving from trusted internal Nginx container bridge IP
        proxy_client = TestClient(prod_app, client=("172.18.0.2", 50000))

        ready = proxy_client.get("/ready")
        self.assertEqual(ready.status_code, 200)
        self.assertEqual(ready.json(), {"status": "ready", "healthy": True})
        self.assertNotIn("checks", ready.json())

        self.assertEqual(
            proxy_client.get("/api/admin/health", headers={"X-API-Key": "viewer-secret"}).status_code,
            403,
        )
        admin_health = proxy_client.get(
            "/api/admin/health", headers={"X-API-Key": "admin-secret"}
        )
        self.assertEqual(admin_health.status_code, 200)
        self.assertIn("evidence_databases", admin_health.json()["checks"])

        # Right-to-left parsing ignores spoofed leftmost XFF entry and buckets by rightmost untrusted IP (203.0.113.10)
        self.assertEqual(
            proxy_client.get("/api/overview", headers={"X-Forwarded-For": "1.1.1.1, 203.0.113.10", "X-API-Key": "viewer-secret"}).status_code,
            200,
        )
        self.assertEqual(
            proxy_client.get("/api/overview", headers={"X-Forwarded-For": "8.8.8.8, 203.0.113.10", "X-API-Key": "viewer-secret"}).status_code,
            200,
        )
        blocked = proxy_client.get(
            "/api/overview", headers={"X-Forwarded-For": "9.9.9.9, 203.0.113.10", "X-API-Key": "viewer-secret"}
        )
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.headers.get("Retry-After"), "60")

        # Untrusted direct client cannot spoof X-Forwarded-For to bypass rate limit
        direct_attacker = TestClient(prod_app, client=("198.51.100.99", 50000))
        self.assertEqual(
            direct_attacker.get("/api/overview", headers={"X-Forwarded-For": "203.0.113.50", "X-API-Key": "viewer-secret"}).status_code,
            200,
        )
        self.assertEqual(
            direct_attacker.get("/api/overview", headers={"X-Forwarded-For": "203.0.113.51", "X-API-Key": "viewer-secret"}).status_code,
            200,
        )
        self.assertEqual(
            direct_attacker.get("/api/overview", headers={"X-Forwarded-For": "203.0.113.52", "X-API-Key": "viewer-secret"}).status_code,
            429,
        )

    def test_run_store_persists_across_restart(self) -> None:
        resp = self.client.post(
            "/api/analysis/run",
            json={"case_id": "case_50"},
            headers={"X-API-Key": "analyst-secret"},
        )
        self.assertEqual(resp.status_code, 200)
        run_id = resp.json()["run_id"]
        self.assertEqual(
            self.client.post(
                "/api/approvals",
                json={"run_id": run_id, "decision": "APPROVED", "reviewer": "lead", "notes": "persist check"},
                headers={"X-API-Key": "approver-secret"},
            ).status_code,
            200,
        )

        # Simulate backend container restart reading same SQLite database file
        restarted_app = create_app(
            dataset_dir=ROOT / "dataset",
            run_db_path=self.db_path,
            output_csv_path=ROOT / "output.csv",
            settings=self.settings,
        )
        restarted_client = TestClient(restarted_app)
        fetched = restarted_client.get(
            f"/api/analysis/{run_id}", headers={"X-API-Key": "viewer-secret"}
        )
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.json()["approval_state"], "APPROVED")
        self.assertEqual(len(fetched.json()["approvals"]), 1)


if __name__ == "__main__":
    unittest.main()
