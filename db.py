"""SQLite persistence layer for tracking applied jobs, company caps, and manual reviews."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from config import DB_PATH


class DatabaseManager:
    """Manages SQLite tables `applied_jobs` and `manual_review` in applications.db."""

    def __init__(self, db_path: Path | str = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_db(self) -> None:
        """Create required tables, migrate older schemas, and create company indexes."""
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS applied_jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_url TEXT UNIQUE NOT NULL,
                    company TEXT NOT NULL,
                    role TEXT NOT NULL,
                    pitch_used TEXT,
                    screening_answers_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                );
                """
            )
            # Migrate pre-existing applied_jobs table if screening_answers_json is missing
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(applied_jobs);").fetchall()
            }
            if "screening_answers_json" not in cols:
                conn.execute(
                    "ALTER TABLE applied_jobs ADD COLUMN screening_answers_json TEXT NOT NULL DEFAULT '{}';"
                )

            # Case-insensitive index on company name for fast per-company cap checks
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_applied_jobs_company_norm
                ON applied_jobs (LOWER(TRIM(company)), status);
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS manual_review (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_url TEXT UNIQUE NOT NULL,
                    company TEXT NOT NULL,
                    role TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    logged_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_manual_review_company_norm
                ON manual_review (LOWER(TRIM(company)));
                """
            )

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    @staticmethod
    def _normalize_company(company_name: str) -> str:
        return " ".join(company_name.strip().lower().split())

    def is_in_manual_review(self, job_url: str) -> bool:
        """Return True if the job URL is already queued in manual_review."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM manual_review WHERE job_url = ? LIMIT 1;",
                (job_url,),
            ).fetchone()
            return row is not None

    def get_applied_status(self, job_url: str) -> str | None:
        """Return the status string from applied_jobs if present, else None."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT status FROM applied_jobs WHERE job_url = ? LIMIT 1;",
                (job_url,),
            ).fetchone()
            return str(row["status"]) if row else None

    def should_skip(self, job_url: str, dry_run: bool = False) -> bool:
        """Decide whether to skip a job URL.

        - Always skip if present in `manual_review`.
        - Always skip if already `applied` in `applied_jobs`.
        - Skip `dry_run` entries only during another `--dry-run` pass so live `--run`
          can still submit previously dry-run jobs.
        """
        if self.is_in_manual_review(job_url):
            return True

        status = self.get_applied_status(job_url)
        if status is None:
            return False
        if dry_run:
            return True
        return status == "applied"

    def count_applied_for_company(
        self,
        company_name: str,
        include_dry_run: bool = False,
    ) -> int:
        """Count applications submitted (and optionally dry-run) for a given company."""
        norm = self._normalize_company(company_name)
        if not norm or norm == "unknown company":
            return 0

        with self._connect() as conn:
            if include_dry_run:
                row = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM applied_jobs
                    WHERE LOWER(TRIM(company)) = ? AND status IN ('applied', 'dry_run');
                    """,
                    (norm,),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM applied_jobs
                    WHERE LOWER(TRIM(company)) = ? AND status = 'applied';
                    """,
                    (norm,),
                ).fetchone()
            return int(row["cnt"]) if row else 0

    def get_today_applied_count(self) -> int:
        """Count live applications submitted today (local date)."""
        today_prefix = datetime.now().astimezone().strftime("%Y-%m-%d")
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM applied_jobs
                WHERE status = 'applied' AND applied_at LIKE ?;
                """,
                (f"{today_prefix}%",),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def log_applied_job(
        self,
        job_url: str,
        company: str,
        role: str,
        pitch_used: str,
        status: str = "applied",
        screening_answers: dict[str, Any] | list[dict[str, Any]] | None = None,
    ) -> None:
        """Insert or update a job application record in `applied_jobs`."""
        screening_json = json.dumps(screening_answers or {}, ensure_ascii=False)
        clean_company = " ".join(company.strip().split())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO applied_jobs (
                    job_url, company, role, pitch_used, screening_answers_json, status, applied_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_url) DO UPDATE SET
                    company = excluded.company,
                    role = excluded.role,
                    pitch_used = excluded.pitch_used,
                    screening_answers_json = excluded.screening_answers_json,
                    status = excluded.status,
                    applied_at = excluded.applied_at;
                """,
                (
                    job_url,
                    clean_company,
                    role.strip(),
                    pitch_used,
                    screening_json,
                    status,
                    self._now_iso(),
                ),
            )

    def log_manual_review(
        self,
        job_url: str,
        company: str,
        role: str,
        reason: str,
    ) -> None:
        """Insert or update a skipped/blocked job in `manual_review`."""
        clean_company = " ".join(company.strip().split())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO manual_review (job_url, company, role, reason, logged_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(job_url) DO UPDATE SET
                    company = excluded.company,
                    role = excluded.role,
                    reason = excluded.reason,
                    logged_at = excluded.logged_at;
                """,
                (job_url, clean_company, role.strip(), reason, self._now_iso()),
            )

    def get_stats(self) -> dict[str, int]:
        """Return summary counts for CLI reporting."""
        with self._connect() as conn:
            applied_total = conn.execute(
                "SELECT COUNT(*) AS cnt FROM applied_jobs WHERE status = 'applied';"
            ).fetchone()["cnt"]
            dry_run_total = conn.execute(
                "SELECT COUNT(*) AS cnt FROM applied_jobs WHERE status = 'dry_run';"
            ).fetchone()["cnt"]
            manual_total = conn.execute(
                "SELECT COUNT(*) AS cnt FROM manual_review;"
            ).fetchone()["cnt"]
            companies_applied = conn.execute(
                "SELECT COUNT(DISTINCT LOWER(TRIM(company))) AS cnt "
                "FROM applied_jobs WHERE status = 'applied';"
            ).fetchone()["cnt"]
        return {
            "applied_total": int(applied_total),
            "applied_today": self.get_today_applied_count(),
            "companies_applied": int(companies_applied),
            "dry_run_total": int(dry_run_total),
            "manual_review_total": int(manual_total),
        }

    def get_recent_applied(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return recent applied and dry-run job records for dashboard inspection."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT job_url, company, role, pitch_used, screening_answers_json, status, applied_at
                FROM applied_jobs
                ORDER BY id DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            try:
                screening = json.loads(row["screening_answers_json"] or "{}")
            except Exception:
                screening = {}
            results.append(
                {
                    "job_url": row["job_url"],
                    "company": row["company"],
                    "role": row["role"],
                    "pitch_used": row["pitch_used"] or "",
                    "screening_answers": screening,
                    "status": row["status"],
                    "applied_at": row["applied_at"],
                }
            )
        return results

    @staticmethod
    def classify_manual_reason(reason: str) -> str:
        """Group raw manual_review reason strings into clean actionable categories."""
        low = (reason or "").lower()
        if "llm_unavailable" in low:
            return "llm_unavailable"
        if "location" in low or "timezone" in low:
            return "location_blocked"
        if "external ats" in low or "target=_blank" in low:
            return "external_ats"
        if "submit_unconfirmed" in low:
            return "submit_unconfirmed"
        if "submit" in low or "required field" in low or "modal" in low:
            return "form_blocked"
        return "other"

    def get_manual_review_items(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return manual_review records ordered newest first with category tags."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT job_url, company, role, reason, logged_at
                FROM manual_review
                ORDER BY id DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        items = []
        for row in rows:
            d = dict(row)
            d["category"] = self.classify_manual_reason(d.get("reason", ""))
            items.append(d)
        return items

    def get_manual_review_summary(self) -> dict[str, int]:
        """Return counts of manual_review items grouped by reason category."""
        with self._connect() as conn:
            rows = conn.execute("SELECT reason FROM manual_review;").fetchall()
        counts: dict[str, int] = {}
        for row in rows:
            cat = self.classify_manual_reason(str(row["reason"]))
            counts[cat] = counts.get(cat, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))

    def clear_manual_review_by_category(self, category: str) -> int:
        """Delete all manual_review rows matching the given category for selective retry."""
        with self._connect() as conn:
            rows = conn.execute("SELECT id, reason FROM manual_review;").fetchall()
            ids = [
                int(r["id"])
                for r in rows
                if self.classify_manual_reason(str(r["reason"])) == category
            ]
            if not ids:
                return 0
            placeholders = ",".join("?" for _ in ids)
            cur = conn.execute(
                f"DELETE FROM manual_review WHERE id IN ({placeholders});",
                ids,
            )
            return int(cur.rowcount or 0)

    def remove_manual_review_item(self, job_url: str) -> None:
        """Delete a job from manual_review so the agent can retry it."""
        with self._connect() as conn:
            conn.execute("DELETE FROM manual_review WHERE job_url = ?;", (job_url,))

    def clear_retryable_manual_review(self) -> int:
        """Delete llm_unavailable and location-broad entries from manual_review for retry."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                DELETE FROM manual_review
                WHERE reason = 'llm_unavailable'
                   OR reason LIKE '%primary location is too broad%';
                """
            )
            return int(cur.rowcount or 0)
