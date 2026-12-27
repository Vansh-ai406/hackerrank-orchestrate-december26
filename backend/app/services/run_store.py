"""SQLite persistence for analysis runs and human approval workflows."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


from backend.app.approvals.state_machine import validate_transition


class RunStore:
    """Thread-safe parameterized SQLite persistence for runs, approvals, and audit records."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS analysis_runs (
                    run_id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL,
                    campaign_id TEXT NOT NULL,
                    as_of TEXT NOT NULL,
                    budget_usd REAL NOT NULL,
                    allocated_usd REAL NOT NULL,
                    unallocated_budget_usd REAL NOT NULL,
                    approval_state TEXT NOT NULL,
                    review_required INTEGER NOT NULL,
                    optimization_status TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    row_json TEXT NOT NULL,
                    trace_json TEXT NOT NULL,
                    creative_json TEXT NOT NULL,
                    explanation_json TEXT NOT NULL,
                    audit_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS approvals (
                    approval_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    previous_state TEXT NOT NULL,
                    new_state TEXT NOT NULL,
                    reviewer TEXT NOT NULL,
                    notes TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (run_id) REFERENCES analysis_runs(run_id)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_analysis_runs_campaign_created "
                "ON analysis_runs (campaign_id, created_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_approvals_run_created "
                "ON approvals (run_id, created_at DESC)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS revoked_sessions (
                    jti TEXT PRIMARY KEY,
                    expires_at INTEGER NOT NULL
                )
                """
            )
            conn.commit()

    def save_run(self, record: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO analysis_runs (
                    run_id, case_id, campaign_id, as_of, budget_usd, allocated_usd,
                    unallocated_budget_usd, approval_state, review_required,
                    optimization_status, request_json, row_json, trace_json,
                    creative_json, explanation_json, audit_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["run_id"],
                    record["case_id"],
                    record["campaign_id"],
                    record["as_of"],
                    float(record["budget_usd"]),
                    float(record["allocated_usd"]),
                    float(record["unallocated_budget_usd"]),
                    record["approval_state"],
                    1 if record["review_required"] else 0,
                    record["optimization_status"],
                    json.dumps(record["request"], ensure_ascii=False),
                    json.dumps(record["row"], ensure_ascii=False),
                    json.dumps(record["trace"], ensure_ascii=False),
                    json.dumps(record["creative"], ensure_ascii=False),
                    json.dumps(record["explanation"], ensure_ascii=False),
                    json.dumps(record["audit"], ensure_ascii=False),
                    record["created_at"],
                ),
            )
            conn.commit()

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM analysis_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                return None
            approvals = [
                dict(item)
                for item in conn.execute(
                    "SELECT * FROM approvals WHERE run_id = ? ORDER BY created_at DESC",
                    (run_id,),
                ).fetchall()
            ]
        return {
            "run_id": row["run_id"],
            "case_id": row["case_id"],
            "campaign_id": row["campaign_id"],
            "as_of": row["as_of"],
            "budget_usd": row["budget_usd"],
            "allocated_usd": row["allocated_usd"],
            "unallocated_budget_usd": row["unallocated_budget_usd"],
            "approval_state": row["approval_state"],
            "review_required": bool(row["review_required"]),
            "optimization_status": row["optimization_status"],
            "request": json.loads(row["request_json"]),
            "row": json.loads(row["row_json"]),
            "scope_directory": json.loads(row["explanation_json"]).get("scope_directory", {}),
            "trace": json.loads(row["trace_json"]),
            "creative": json.loads(row["creative_json"]),
            "explanation": json.loads(row["explanation_json"]),
            "audit": json.loads(row["audit_json"]),
            "created_at": row["created_at"],
            "approvals": approvals,
        }

    def list_runs(self, limit: int = 50, campaign_id: str | None = None) -> list[dict[str, Any]]:
        query = (
            "SELECT run_id, case_id, campaign_id, as_of, budget_usd, allocated_usd, "
            "unallocated_budget_usd, approval_state, review_required, optimization_status, created_at "
            "FROM analysis_runs"
        )
        params: list[Any] = []
        if campaign_id:
            query += " WHERE campaign_id = ?"
            params.append(campaign_id)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [
            {
                "run_id": row["run_id"],
                "case_id": row["case_id"],
                "campaign_id": row["campaign_id"],
                "as_of": row["as_of"],
                "budget_usd": row["budget_usd"],
                "allocated_usd": row["allocated_usd"],
                "unallocated_budget_usd": row["unallocated_budget_usd"],
                "approval_state": row["approval_state"],
                "review_required": bool(row["review_required"]),
                "optimization_status": row["optimization_status"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def record_approval(
        self,
        run_id: str,
        new_state: str,
        reviewer: str,
        notes: str,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        approval_id = f"apr_{uuid.uuid4().hex[:12]}"
        with self._connect() as conn:
            row = conn.execute(
                "SELECT approval_state FROM analysis_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Analysis run '{run_id}' was not found.")
            current_state = row["approval_state"]
            validate_transition(current_state, new_state)
            conn.execute(
                "UPDATE analysis_runs SET approval_state = ? WHERE run_id = ?",
                (new_state, run_id),
            )
            conn.execute(
                """
                INSERT INTO approvals (
                    approval_id, run_id, previous_state, new_state, reviewer, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (approval_id, run_id, current_state, new_state, reviewer, notes, now),
            )
            conn.commit()
        return {
            "approval_id": approval_id,
            "run_id": run_id,
            "state": new_state,
            "reviewer": reviewer,
            "notes": notes,
            "created_at": now,
            "auto_spend_executed": False,
            "message": "Human approval decision recorded. No advertising spend was automatically executed.",
        }

    def revoke_session(self, jti: str, expires_at: int) -> None:
        if not jti:
            return
        now_ts = int(datetime.now(timezone.utc).timestamp())
        with self._connect() as conn:
            conn.execute("DELETE FROM revoked_sessions WHERE expires_at <= ?", (now_ts,))
            conn.execute(
                "INSERT OR REPLACE INTO revoked_sessions (jti, expires_at) VALUES (?, ?)",
                (jti, int(expires_at)),
            )

    def is_session_revoked(self, jti: str) -> bool:
        if not jti:
            return False
        now_ts = int(datetime.now(timezone.utc).timestamp())
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM revoked_sessions WHERE jti = ? AND expires_at > ?",
                (jti, now_ts),
            ).fetchone()
        return row is not None
