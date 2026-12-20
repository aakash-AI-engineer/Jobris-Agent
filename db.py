"""SQLite persistence layer for tracking applied jobs, company caps, and manual reviews."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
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
            if "portal" not in cols:
                conn.execute(
                    "ALTER TABLE applied_jobs ADD COLUMN portal TEXT NOT NULL DEFAULT 'wellfound';"
                )
            if "external_job_id" not in cols:
                conn.execute(
                    "ALTER TABLE applied_jobs ADD COLUMN external_job_id TEXT NOT NULL DEFAULT '';"
                )
            if "dedupe_hash" not in cols:
                conn.execute(
                    "ALTER TABLE applied_jobs ADD COLUMN dedupe_hash TEXT NOT NULL DEFAULT '';"
                )

            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_applied_portal_ext
                ON applied_jobs (portal, external_job_id);
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_applied_portal_hash
                ON applied_jobs (portal, dedupe_hash);
                """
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
            mr_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(manual_review);").fetchall()
            }
            if "portal" not in mr_cols:
                conn.execute(
                    "ALTER TABLE manual_review ADD COLUMN portal TEXT NOT NULL DEFAULT 'wellfound';"
                )
            if "external_job_id" not in mr_cols:
                conn.execute(
                    "ALTER TABLE manual_review ADD COLUMN external_job_id TEXT NOT NULL DEFAULT '';"
                )
            if "dedupe_hash" not in mr_cols:
                conn.execute(
                    "ALTER TABLE manual_review ADD COLUMN dedupe_hash TEXT NOT NULL DEFAULT '';"
                )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_manual_portal_ext
                ON manual_review (portal, external_job_id);
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_manual_portal_hash
                ON manual_review (portal, dedupe_hash);
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS learned_qa (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    question_norm TEXT UNIQUE NOT NULL,
                    question_raw TEXT NOT NULL,
                    field_type TEXT NOT NULL DEFAULT 'textarea',
                    answer_used TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'llm',
                    confidence REAL NOT NULL DEFAULT 0.75,
                    role_context_sample TEXT NOT NULL DEFAULT '',
                    times_used INTEGER NOT NULL DEFAULT 1,
                    user_approved INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                """
            )
            qa_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(learned_qa);").fetchall()
            }
            if "confidence" not in qa_cols:
                conn.execute(
                    "ALTER TABLE learned_qa ADD COLUMN confidence REAL NOT NULL DEFAULT 0.75;"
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

    @staticmethod
    def compute_dedupe_hash(company: str, title: str, location: str = "") -> str:
        """Stable SHA-256 fingerprint for deduplicating reposted roles across searches."""
        norm = "|".join(
            " ".join(part.strip().lower().split())
            for part in (company, title, location)
        )
        return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]

    def is_portal_job_seen(
        self,
        portal: str,
        external_job_id: str = "",
        company: str = "",
        title: str = "",
        location: str = "",
        dry_run: bool = False,
    ) -> bool:
        """Check whether a portal job (by external ID or company+title+location hash) was already processed."""
        d_hash = self.compute_dedupe_hash(company, title, location) if (company or title) else ""
        with self._connect() as conn:
            if external_job_id:
                row = conn.execute(
                    "SELECT 1 FROM manual_review WHERE portal = ? AND external_job_id = ? LIMIT 1;",
                    (portal, external_job_id),
                ).fetchone()
                if row:
                    return True
                row2 = conn.execute(
                    "SELECT status FROM applied_jobs WHERE portal = ? AND external_job_id = ? LIMIT 1;",
                    (portal, external_job_id),
                ).fetchone()
                if row2:
                    if dry_run:
                        return True
                    if str(row2["status"]) in ("applied", "awaiting_review", "external_handoff"):
                        return True

            if d_hash:
                row3 = conn.execute(
                    "SELECT 1 FROM manual_review WHERE portal = ? AND dedupe_hash = ? LIMIT 1;",
                    (portal, d_hash),
                ).fetchone()
                if row3:
                    return True
                row4 = conn.execute(
                    "SELECT status FROM applied_jobs WHERE portal = ? AND dedupe_hash = ? LIMIT 1;",
                    (portal, d_hash),
                ).fetchone()
                if row4:
                    if dry_run:
                        return True
                    if str(row4["status"]) in ("applied", "awaiting_review", "external_handoff"):
                        return True
        return False

    def log_applied_job(
        self,
        job_url: str,
        company: str,
        role: str,
        pitch_used: str,
        status: str = "applied",
        screening_answers: dict[str, Any] | list[dict[str, Any]] | None = None,
        portal: str = "wellfound",
        external_job_id: str = "",
        location: str = "",
    ) -> None:
        """Insert or update a job application record in `applied_jobs`."""
        screening_json = json.dumps(screening_answers or {}, ensure_ascii=False)
        clean_company = " ".join(company.strip().split())
        d_hash = self.compute_dedupe_hash(clean_company, role, location)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO applied_jobs (
                    job_url, company, role, pitch_used, screening_answers_json,
                    status, applied_at, portal, external_job_id, dedupe_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_url) DO UPDATE SET
                    company = excluded.company,
                    role = excluded.role,
                    pitch_used = excluded.pitch_used,
                    screening_answers_json = excluded.screening_answers_json,
                    status = excluded.status,
                    applied_at = excluded.applied_at,
                    portal = excluded.portal,
                    external_job_id = CASE
                        WHEN excluded.external_job_id != '' THEN excluded.external_job_id
                        ELSE applied_jobs.external_job_id
                    END,
                    dedupe_hash = excluded.dedupe_hash;
                """,
                (
                    job_url,
                    clean_company,
                    role.strip(),
                    pitch_used,
                    screening_json,
                    status,
                    self._now_iso(),
                    portal,
                    external_job_id,
                    d_hash,
                ),
            )

    def log_manual_review(
        self,
        job_url: str,
        company: str,
        role: str,
        reason: str,
        portal: str = "wellfound",
        external_job_id: str = "",
        location: str = "",
    ) -> None:
        """Insert or update a skipped/blocked/review job in `manual_review`."""
        clean_company = " ".join(company.strip().split())
        d_hash = self.compute_dedupe_hash(clean_company, role, location)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO manual_review (
                    job_url, company, role, reason, logged_at, portal, external_job_id, dedupe_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_url) DO UPDATE SET
                    company = excluded.company,
                    role = excluded.role,
                    reason = excluded.reason,
                    logged_at = excluded.logged_at,
                    portal = excluded.portal,
                    external_job_id = CASE
                        WHEN excluded.external_job_id != '' THEN excluded.external_job_id
                        ELSE manual_review.external_job_id
                    END,
                    dedupe_hash = excluded.dedupe_hash;
                """,
                (
                    job_url,
                    clean_company,
                    role.strip(),
                    reason,
                    self._now_iso(),
                    portal,
                    external_job_id,
                    d_hash,
                ),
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
            learned_total = conn.execute(
                "SELECT COUNT(*) AS cnt FROM learned_qa;"
            ).fetchone()["cnt"]
            learned_user = conn.execute(
                "SELECT COUNT(*) AS cnt FROM learned_qa WHERE source = 'user' OR user_approved = 1;"
            ).fetchone()["cnt"]
        return {
            "applied_total": int(applied_total),
            "applied_today": self.get_today_applied_count(),
            "companies_applied": int(companies_applied),
            "dry_run_total": int(dry_run_total),
            "manual_review_total": int(manual_total),
            "learned_qa_total": int(learned_total),
            "learned_user_total": int(learned_user),
        }

    def get_daily_activity(self, days: int = 7) -> list[dict[str, Any]]:
        """Return per-day counts for the past N local days ending today."""
        now_local = datetime.now().astimezone()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, applied_at FROM applied_jobs;"
            ).fetchall()

        counts_by_date: dict[str, dict[str, int]] = {}
        for row in rows:
            date_part = str(row["applied_at"] or "")[:10]
            if not date_part:
                continue
            bucket = counts_by_date.setdefault(date_part, {"applied": 0, "dry_run": 0})
            if row["status"] == "applied":
                bucket["applied"] += 1
            elif row["status"] == "dry_run":
                bucket["dry_run"] += 1

        series: list[dict[str, Any]] = []
        for offset in range(days - 1, -1, -1):
            day = now_local - timedelta(days=offset)
            date_str = day.strftime("%Y-%m-%d")
            label = "Today" if offset == 0 else day.strftime("%a")
            bucket = counts_by_date.get(date_str, {"applied": 0, "dry_run": 0})
            series.append(
                {
                    "date": date_str,
                    "label": label,
                    "applied": bucket["applied"],
                    "dry_run": bucket["dry_run"],
                    "total": bucket["applied"] + bucket["dry_run"],
                    "is_today": offset == 0,
                }
            )
        return series

    @staticmethod
    def normalize_question_key(question: str) -> str:
        """Canonical normalized key for matching screening questions."""
        cleaned = re.sub(r"[^a-z0-9\s]", " ", (question or "").lower())
        return " ".join(cleaned.split())[:220]

    @staticmethod
    def _question_tokens(question: str) -> set[str]:
        stop = {
            "the", "a", "an", "to", "for", "of", "in", "on", "with", "and", "or",
            "is", "are", "you", "your", "do", "have", "please", "what", "why", "how",
        }
        norm = DatabaseManager.normalize_question_key(question)
        return {tok for tok in norm.split() if len(tok) > 1 and tok not in stop}

    def upsert_learned_qa(
        self,
        question_raw: str,
        answer: str,
        source: str = "llm",
        confidence: float | None = None,
    ) -> dict[str, Any]:
        """Store or update a learned Q&A rule; preserves user-verified answers over LLM updates."""
        q_raw = " ".join((question_raw or "").strip().split())
        q_norm = self.normalize_question_key(q_raw)
        ans = (answer or "").strip()
        if not q_norm or not ans:
            return {"ok": False, "error": "Question and answer must be non-empty."}

        now = self._now_iso()
        is_user_src = source in ("user", "user_verified")
        user_approved = 1 if is_user_src else 0
        conf = float(confidence if confidence is not None else (1.0 if is_user_src else 0.78))
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id, source, user_approved, times_used FROM learned_qa WHERE question_norm = ? LIMIT 1;",
                (q_norm,),
            ).fetchone()
            if existing:
                is_user = existing["source"] in ("user", "user_verified") or int(existing["user_approved"] or 0) == 1
                if is_user and not is_user_src:
                    conn.execute(
                        "UPDATE learned_qa SET times_used = times_used + 1, updated_at = ? WHERE id = ?;",
                        (now, existing["id"]),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE learned_qa
                        SET question_raw = ?, answer_used = ?, source = ?, confidence = ?,
                            user_approved = ?, times_used = times_used + 1, updated_at = ?
                        WHERE id = ?;
                        """,
                        (q_raw, ans, source, conf, user_approved, now, existing["id"]),
                    )
                row_id = int(existing["id"])
            else:
                cur = conn.execute(
                    """
                    INSERT INTO learned_qa (
                        question_norm, question_raw, field_type, answer_used,
                        source, confidence, role_context_sample, times_used, user_approved, updated_at
                    )
                    VALUES (?, ?, 'textarea', ?, ?, ?, '', 1, ?, ?);
                    """,
                    (q_norm, q_raw, ans, source, conf, user_approved, now),
                )
                row_id = int(cur.lastrowid or 0)
        return {
            "ok": True,
            "id": row_id,
            "question_key": q_norm,
            "source": source,
            "confidence": conf,
        }

    @staticmethod
    def _row_to_qa_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["answer"] = d.get("answer_used", "")
        d["question_key"] = d.get("question_norm", "")
        d["confidence"] = float(d.get("confidence", 0.75) or 0.75)
        return d

    def find_learned_qa(self, question_raw: str) -> dict[str, Any] | None:
        """Find exact or high-overlap learned Q&A rule, preferring user-verified answers."""
        q_norm = self.normalize_question_key(question_raw)
        if not q_norm:
            return None
        with self._connect() as conn:
            exact = conn.execute(
                "SELECT * FROM learned_qa WHERE question_norm = ? LIMIT 1;",
                (q_norm,),
            ).fetchone()
            if exact:
                return self._row_to_qa_dict(exact)

            target_tokens = self._question_tokens(question_raw)
            if len(target_tokens) < 2:
                return None

            rows = conn.execute(
                "SELECT * FROM learned_qa ORDER BY CASE WHEN source IN ('user', 'user_verified') OR user_approved = 1 THEN 0 ELSE 1 END, times_used DESC;"
            ).fetchall()

        best_row: dict[str, Any] | None = None
        best_score = 0.0
        for row in rows:
            cand_tokens = self._question_tokens(row["question_raw"])
            if not cand_tokens:
                continue
            union = target_tokens | cand_tokens
            score = len(target_tokens & cand_tokens) / len(union) if union else 0.0
            if row["source"] in ("user", "user_verified") or int(row["user_approved"] or 0) == 1:
                score += 0.05
            if score >= 0.78 and score > best_score:
                best_score = score
                best_row = self._row_to_qa_dict(row)
        return best_row

    def increment_learned_qa_usage(self, qa_id: int) -> None:
        """Record reuse of a learned answer."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE learned_qa SET times_used = times_used + 1, updated_at = ? WHERE id = ?;",
                (self._now_iso(), qa_id),
            )

    def get_learned_qa_list(self, limit: int = 120) -> list[dict[str, Any]]:
        """Return learned Q&A pairs ordered by user-verified first, then usage count."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, question_norm, question_raw, answer_used, source, confidence, times_used, user_approved, updated_at
                FROM learned_qa
                ORDER BY CASE WHEN source IN ('user', 'user_verified') OR user_approved = 1 THEN 0 ELSE 1 END, times_used DESC, id DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [self._row_to_qa_dict(r) for r in rows]

    def delete_learned_qa(self, qa_id: int) -> None:
        """Delete a learned Q&A rule by ID."""
        with self._connect() as conn:
            conn.execute("DELETE FROM learned_qa WHERE id = ?;", (qa_id,))

    def get_recent_applied(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return recent applied and dry-run job records for dashboard inspection."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT job_url, company, role, pitch_used, screening_answers_json, status, applied_at, portal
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
                    "portal": row["portal"] if "portal" in row.keys() else "wellfound",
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
        if "external ats" in low or "external_handoff" in low or "target=_blank" in low:
            return "external_ats"
        if "awaiting_review" in low or "assist prefill" in low or "custom question" in low:
            return "awaiting_review"
        if "captcha" in low or "checkpoint" in low or "2fa" in low or "rate limit" in low:
            return "checkpoint_blocked"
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
                SELECT job_url, company, role, reason, logged_at, portal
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
        """Delete llm_unavailable, submit_unconfirmed, and location-broad entries for retry."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                DELETE FROM manual_review
                WHERE reason = 'llm_unavailable'
                   OR reason = 'submit_unconfirmed'
                   OR reason LIKE '%primary location is too broad%'
                   OR reason LIKE '%profile location is too broad%';
                """
            )
            return int(cur.rowcount or 0)
