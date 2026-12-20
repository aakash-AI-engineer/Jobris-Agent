"""LinkedIn Assist / Prefill + Human-in-the-Loop portal adapter."""

from __future__ import annotations

import json
import logging
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote_plus, urljoin, urlsplit

from playwright.sync_api import BrowserContext, Locator, Page, sync_playwright

from config import (
    BASE_DIR,
    DEFAULT_NOTE_MAX_CHARS,
    EXTERNAL_ATS_DOMAINS,
    MAX_EXPERIENCE_YEARS,
    RoleContext,
    USER_AGENT,
    VIEWPORT,
)
from db import DatabaseManager
from pitch_generator import PitchGenerationError, PitchGenerator

from .base import BasePortalAdapter, JobListing

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = BASE_DIR / "config" / "portals" / "linkedin.json"


class LinkedInSafetyStop(RuntimeError):
    """Raised immediately when LinkedIn triggers a CAPTCHA, checkpoint, 2FA, or rate limit."""


class LinkedInAdapter(BasePortalAdapter):
    """Session-isolated LinkedIn Jobs adapter defaulting to Assist / Prefill before Submit."""

    portal_name = "linkedin"

    def __init__(
        self,
        db: DatabaseManager,
        pitch_generator: PitchGenerator,
        config_path: Path | str = DEFAULT_CONFIG_PATH,
        assist_mode: bool = True,
        session_cap: int | None = None,
        on_event: Callable[[str], None] | None = None,
        on_frame: Callable[[bytes], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.db = db
        self.pitch_generator = pitch_generator
        self.config_path = Path(config_path)
        self.cfg = self._load_config(self.config_path)
        self.profile_dir = str(BASE_DIR / self.cfg.get("profile_dir", "playwright_profile_linkedin"))
        self.assist_mode = assist_mode
        pacing = self.cfg.get("pacing", {})
        self.min_delay = float(pacing.get("min_delay_seconds", 3.0))
        self.max_delay = float(pacing.get("max_delay_seconds", 6.5))
        self.session_cap = int(session_cap or pacing.get("session_cap", 15))
        self.on_event = on_event
        self.on_frame = on_frame
        self.stop_event = stop_event

    @staticmethod
    def _load_config(path: Path) -> dict[str, Any]:
        if not path.exists():
            raise FileNotFoundError(f"Missing LinkedIn portal config: {path}")
        return json.loads(path.read_text(encoding="utf-8"))

    def _emit(self, message: str, level: int = logging.INFO) -> None:
        logger.log(level, "%s", message)
        if self.on_event is not None:
            try:
                self.on_event(message)
            except Exception:
                pass

    def _should_stop(self) -> bool:
        return self.stop_event is not None and self.stop_event.is_set()

    def _capture_frame(self, page: Page) -> None:
        if self.on_frame is None:
            return
        try:
            self.on_frame(page.screenshot(type="jpeg", quality=68, full_page=False, timeout=2500))
        except Exception:
            pass

    def _random_delay(self) -> None:
        delay = random.uniform(self.min_delay, self.max_delay)
        time.sleep(delay)

    def _launch_context(self, playwright, headless: bool | None = None) -> BrowserContext:
        """Launch Chromium using LinkedIn's isolated persistent profile directory."""
        if headless is None:
            env_headless = os.getenv("HEADLESS", "").strip().lower()
            if env_headless in ("1", "true", "yes"):
                headless = True
            elif os.name != "nt" and not os.environ.get("DISPLAY"):
                headless = True
            else:
                headless = False
        Path(self.profile_dir).mkdir(parents=True, exist_ok=True)
        return playwright.chromium.launch_persistent_context(
            user_data_dir=self.profile_dir,
            headless=headless,
            slow_mo=90,
            viewport=VIEWPORT,
            user_agent=USER_AGENT,
            locale="en-IN",
            timezone_id="Asia/Kolkata",
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--start-maximized",
            ],
        )

    def _check_safety_stop(self, page: Page) -> None:
        """Immediately halt if LinkedIn presents CAPTCHA, 2FA checkpoint, authwall, or rate limits."""
        safety = self.cfg.get("safety", {})
        url_lower = (page.url or "").lower()
        for cue in safety.get("stop_on_checkpoint_urls", []):
            if cue.lower() in url_lower:
                raise LinkedInSafetyStop(
                    f"LinkedIn auth/checkpoint detected at URL '{page.url}'. Manual login/verification required."
                )

        try:
            body_text = (page.locator("body").inner_text(timeout=1500) or "").lower()
        except Exception:
            body_text = ""

        for text_cue in safety.get("captcha_text_cues", []):
            if text_cue.lower() in body_text:
                raise LinkedInSafetyStop(
                    f"LinkedIn safety/CAPTCHA cue detected ('{text_cue}'). Stopping immediately."
                )

    @staticmethod
    def _extract_job_id(url: str, attr_id: str = "") -> str:
        if attr_id and attr_id.strip().isdigit():
            return attr_id.strip()
        m = re.search(r"/jobs/view/(\d+)", url or "")
        if m:
            return m.group(1)
        m2 = re.search(r"currentJobId=(\d+)", url or "")
        return m2.group(1) if m2 else ""

    @staticmethod
    def _exceeds_experience_slab(
        title: str,
        description: str,
        max_years: int = MAX_EXPERIENCE_YEARS,
    ) -> str | None:
        """Keep LinkedIn discovery inside the 0-3 year experience slab."""
        senior_match = re.search(
            r"\b(senior|sr\.?|staff|principal|distinguished|architect|director|vp|vice\s+president|head\s+of|manager|cto|tech\s+lead|team\s+lead|lead\b|iii|iv)\b",
            title or "",
            re.IGNORECASE,
        )
        if senior_match:
            return f"senior title '{senior_match.group(1)}'"

        combined = f"{title}\n{description}"
        for m in re.finditer(
            r"(?:experience\s*[:\n]?\s*|minimum\s+|at\s+least\s+|min\.?\s+)?(\d{1,2})\s*(?:\+|-\s*\d{1,2}|–\s*\d{1,2}|\s*to\s*\d{1,2})?\s*(?:years?|yrs?)\b",
            combined,
            re.IGNORECASE,
        ):
            try:
                min_yrs = int(m.group(1))
            except ValueError:
                continue
            snippet = combined[max(0, m.start() - 25) : min(len(combined), m.end() + 25)].lower()
            if any(noise in snippet for noise in ("in business", "established", "founded", "company", "pto", "401k")):
                continue
            if max_years < min_yrs <= 20:
                return f"requires {m.group(0).strip()} (> {max_years} yrs slab)"
        return None

    @staticmethod
    def _first_visible(root: Page | Locator, selectors: list[str], timeout_ms: int = 1000) -> Locator | None:
        for sel in selectors:
            try:
                loc = root.locator(sel).first
                if loc.count() > 0 and loc.is_visible(timeout=timeout_ms):
                    return loc
            except Exception:
                continue
        return None

    def search_jobs(
        self,
        page: Page,
        query: str,
        location: str,
        limit: int = 25,
    ) -> list[JobListing]:
        """Navigate to LinkedIn Jobs search and return normalized JobListing items."""
        selectors = self.cfg.get("selectors", {})
        template = self.cfg.get(
            "search_url_template",
            "https://www.linkedin.com/jobs/search/?keywords={query}&location={location}&f_E=2%2C3&f_AL=true",
        )
        search_url = template.format(query=quote_plus(query), location=quote_plus(location))
        self._emit(f"[LinkedIn] Searching: {query} @ {location}")
        page.goto(search_url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2500)
        self._check_safety_stop(page)
        self._capture_frame(page)

        for _ in range(4):
            if self._should_stop():
                break
            page.mouse.wheel(0, 900)
            page.wait_for_timeout(600)

        cards = page.locator(selectors.get("job_card", "li.jobs-search-results__list-item"))
        count = min(cards.count(), max(limit * 2, limit))
        listings: list[JobListing] = []
        seen_urls: set[str] = set()

        for idx in range(count):
            if len(listings) >= limit:
                break
            card = cards.nth(idx)
            try:
                attr_id = card.get_attribute("data-occludable-job-id") or card.get_attribute("data-job-id") or ""
                link = card.locator(selectors.get("card_title", "a")).first
                if link.count() == 0:
                    continue
                href = link.get_attribute("href") or ""
                title = " ".join((link.inner_text(timeout=800) or "").split())
                if not href or not title:
                    continue
                full_url = urljoin(self.cfg.get("base_url", "https://www.linkedin.com"), href.split("?")[0])
                if full_url in seen_urls:
                    continue
                seen_urls.add(full_url)

                company_loc = card.locator(selectors.get("card_company", ".job-card-container__primary-description")).first
                company = " ".join((company_loc.inner_text(timeout=600) or "").split()) if company_loc.count() > 0 else "Unknown Company"

                loc_el = card.locator(selectors.get("card_location", ".job-card-container__metadata-item")).first
                loc_text = " ".join((loc_el.inner_text(timeout=600) or "").split()) if loc_el.count() > 0 else location

                card_text = (card.inner_text(timeout=600) or "").lower()
                is_easy = "easy apply" in card_text
                ext_id = self._extract_job_id(href, attr_id)

                listings.append(
                    JobListing(
                        portal=self.portal_name,
                        external_job_id=ext_id,
                        url=full_url,
                        apply_url=full_url,
                        title=title,
                        company=company,
                        location=loc_text,
                        is_easy_apply=is_easy,
                    )
                )
            except Exception:
                continue

        self._emit(f"[LinkedIn] Discovered {len(listings)} unique roles.")
        return listings

    def extract_job_details(self, page: Page, job: JobListing) -> JobListing:
        """Open job details page and populate JD, apply button status, and external URL if any."""
        selectors = self.cfg.get("selectors", {})
        page.goto(job.url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(1800)
        self._check_safety_stop(page)
        self._capture_frame(page)

        desc_el = self._first_visible(page, [selectors.get("detail_description", "#job-details")], timeout_ms=2000)
        if desc_el is not None:
            try:
                job.description = " ".join((desc_el.inner_text(timeout=1500) or "").split())
            except Exception:
                pass

        apply_btn = self._first_visible(page, selectors.get("apply_button", ["button.jobs-apply-button"]), timeout_ms=1500)
        if apply_btn is not None:
            try:
                btn_text = (apply_btn.inner_text(timeout=800) or "").lower()
                aria = (apply_btn.get_attribute("aria-label") or "").lower()
                href = apply_btn.get_attribute("href") or ""
                if "easy apply" in btn_text or "easy apply" in aria:
                    job.is_easy_apply = True
                elif href:
                    job.is_easy_apply = False
                    job.apply_url = href
            except Exception:
                pass

        return job

    def _resolve_qa_answer(
        self,
        question_text: str,
        role_context: RoleContext,
        max_chars: int = DEFAULT_NOTE_MAX_CHARS,
    ) -> tuple[str, str, float]:
        """Lookup normalized Q&A memory first; generate & store new draft with confidence score."""
        learned = self.db.find_learned_qa(question_text)
        if learned:
            conf = float(learned.get("confidence", 0.75))
            src = str(learned.get("source", "llm"))
            if src in ("user", "user_verified") or conf >= 0.75:
                self.db.increment_learned_qa_usage(int(learned["id"]))
                ans = str(learned["answer"])[:max_chars].strip()
                return ans, src, conf

        result = self.pitch_generator.answer_screening_question(
            question_text=question_text,
            role_context=role_context,
            max_chars=max_chars,
        )
        src = "llm_draft" if not result.fallback_used else "fallback_draft"
        conf = 0.75 if not result.fallback_used else 0.55
        self.db.upsert_learned_qa(question_text, result.pitch, source=src, confidence=conf)
        return result.pitch, src, conf

    def _prefill_modal_step(
        self,
        modal: Locator,
        role_context: RoleContext,
    ) -> tuple[dict[str, str], list[str]]:
        """Prefill text/textarea inputs inside the current LinkedIn Easy Apply step."""
        answers: dict[str, str] = {}
        low_conf_questions: list[str] = []
        fields = modal.locator("input[type='text'], input[type='number'], textarea")
        total = min(fields.count(), 12)

        for idx in range(total):
            field = fields.nth(idx)
            try:
                if not field.is_visible(timeout=400) or not field.is_enabled(timeout=400):
                    continue
                current_val = (field.input_value(timeout=400) or "").strip()
                if current_val:
                    continue

                field_id = field.get_attribute("id") or ""
                label_text = ""
                if field_id:
                    lbl = modal.locator(f"label[for='{field_id}']").first
                    if lbl.count() > 0:
                        label_text = " ".join((lbl.inner_text(timeout=400) or "").split())
                if not label_text:
                    label_text = field.get_attribute("aria-label") or field.get_attribute("placeholder") or ""
                label_text = label_text.strip()
                if not label_text:
                    continue

                input_type = (field.get_attribute("type") or "text").lower()
                if input_type == "number" or "years" in label_text.lower():
                    # Grounded default for 2 years experience unless custom rule exists
                    learned = self.db.find_learned_qa(label_text)
                    ans = str(learned["answer"]) if learned else "2"
                    answers[label_text] = ans
                    field.fill(ans)
                else:
                    ans, src, conf = self._resolve_qa_answer(label_text, role_context, max_chars=450)
                    answers[label_text] = ans
                    field.fill(ans)
                    if conf < 0.65:
                        low_conf_questions.append(label_text)
            except Exception:
                continue

        return answers, low_conf_questions

    def prepare_application(
        self,
        page: Page,
        job: JobListing,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Deduplicate, draft adaptive pitch, prefill Easy Apply, and hold before final Submit."""
        if self.db.is_portal_job_seen(
            portal=self.portal_name,
            external_job_id=job.external_job_id,
            company=job.company,
            title=job.title,
            location=job.location,
            dry_run=dry_run,
        ):
            return {"status": "skipped_duplicate"}

        exp_reason = self._exceeds_experience_slab(job.title, job.description)
        if exp_reason:
            self._emit(f"[LinkedIn] Skipping {job.title} @ {job.company} ({exp_reason})")
            return {"status": "skipped_experience_slab", "reason": exp_reason}

        role_ctx = RoleContext(
            job_url=job.url,
            company_name=job.company,
            role_title=job.title,
            location_info=job.location,
            skills=job.skills,
            job_description=job.description,
        )

        try:
            pitch_res = self.pitch_generator.draft_cover_note(role_ctx, max_chars=DEFAULT_NOTE_MAX_CHARS)
            pitch = pitch_res.pitch
        except PitchGenerationError as exc:
            self.db.log_manual_review(
                job_url=job.url,
                company=job.company,
                role=job.title,
                reason=f"llm_unavailable: {exc}",
                portal=self.portal_name,
                external_job_id=job.external_job_id,
                location=job.location,
            )
            return {"status": "llm_unavailable"}

        # Detect external ATS handoff or non-Easy Apply redirect
        selectors = self.cfg.get("selectors", {})
        if not job.is_easy_apply:
            target_url = job.apply_url or job.url
            self.db.log_manual_review(
                job_url=job.url,
                company=job.company,
                role=job.title,
                reason=f"external_handoff: {target_url}",
                portal=self.portal_name,
                external_job_id=job.external_job_id,
                location=job.location,
            )
            return {"status": "external_handoff", "url": target_url, "pitch": pitch}

        if dry_run:
            self.db.log_applied_job(
                job_url=job.url,
                company=job.company,
                role=job.title,
                pitch_used=pitch,
                status="dry_run",
                portal=self.portal_name,
                external_job_id=job.external_job_id,
                location=job.location,
            )
            return {"status": "dry_run", "pitch": pitch}

        # Open Easy Apply modal and prefill without final Submit (Assist / Human-in-the-Loop)
        apply_btn = self._first_visible(page, selectors.get("apply_button", ["button.jobs-apply-button"]), timeout_ms=2000)
        if apply_btn is None:
            self.db.log_manual_review(
                job_url=job.url,
                company=job.company,
                role=job.title,
                reason="external_handoff: Apply button missing or external link",
                portal=self.portal_name,
                external_job_id=job.external_job_id,
                location=job.location,
            )
            return {"status": "external_handoff", "url": job.url, "pitch": pitch}

        apply_btn.click(timeout=4000)
        page.wait_for_timeout(1400)
        self._check_safety_stop(page)

        # Check if clicking Apply redirected externally to Workday/Greenhouse/Lever
        cur_host = urlsplit(page.url).netloc.lower()
        if any(ext in cur_host for ext in EXTERNAL_ATS_DOMAINS) or "linkedin.com" not in cur_host:
            self.db.log_manual_review(
                job_url=job.url,
                company=job.company,
                role=job.title,
                reason=f"external_handoff: redirected to {page.url}",
                portal=self.portal_name,
                external_job_id=job.external_job_id,
                location=job.location,
            )
            return {"status": "external_handoff", "url": page.url, "pitch": pitch}

        modal = self._first_visible(page, selectors.get("modal", ["div.jobs-easy-apply-modal"]), timeout_ms=2500)
        if modal is None:
            self.db.log_manual_review(
                job_url=job.url,
                company=job.company,
                role=job.title,
                reason="form_blocked: Easy Apply modal did not open",
                portal=self.portal_name,
                external_job_id=job.external_job_id,
                location=job.location,
            )
            return {"status": "form_blocked", "pitch": pitch}

        screening_answers: dict[str, str] = {}
        low_conf: list[str] = []
        for _ in range(4):
            step_ans, step_low = self._prefill_modal_step(modal, role_ctx)
            screening_answers.update(step_ans)
            low_conf.extend(step_low)
            self._capture_frame(page)

            submit_btn = self._first_visible(modal, selectors.get("modal_submit_button", []), timeout_ms=500)
            if submit_btn is not None:
                # Assist / Prefill mode pauses BEFORE final submission for human review
                break

            next_btn = self._first_visible(modal, selectors.get("modal_next_button", []), timeout_ms=700)
            if next_btn is None:
                break
            next_btn.click(timeout=2500)
            page.wait_for_timeout(900)

        self.db.log_applied_job(
            job_url=job.url,
            company=job.company,
            role=job.title,
            pitch_used=pitch,
            status="awaiting_review",
            screening_answers=screening_answers,
            portal=self.portal_name,
            external_job_id=job.external_job_id,
            location=job.location,
        )
        review_note = (
            f"awaiting_review: Assist prefill ready ({len(screening_answers)} fields); verify & submit"
            + (f" | low-confidence Qs: {', '.join(low_conf[:2])}" if low_conf else "")
        )
        self.db.log_manual_review(
            job_url=job.url,
            company=job.company,
            role=job.title,
            reason=review_note,
            portal=self.portal_name,
            external_job_id=job.external_job_id,
            location=job.location,
        )
        return {
            "status": "awaiting_review",
            "pitch": pitch,
            "screening_answers": screening_answers,
            "low_confidence_questions": low_conf,
        }

    def login_mode(self, interactive_stdin: bool = True) -> None:
        """Open isolated LinkedIn Chromium profile so user can sign in once cleanly."""
        with sync_playwright() as p:
            context = self._launch_context(p, headless=False)
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(self.cfg.get("login_url", "https://www.linkedin.com/login"), wait_until="domcontentloaded")
            self._capture_frame(page)
            self._emit(f"[LinkedIn] Login browser open using isolated profile: {self.profile_dir}")
            if interactive_stdin:
                input("Complete LinkedIn sign-in/2FA in Chromium, then press Enter to save session...")
            else:
                while not self._should_stop():
                    try:
                        if page.is_closed():
                            break
                        self._capture_frame(page)
                        page.wait_for_timeout(1200)
                    except Exception:
                        break
            context.close()

    def run(
        self,
        dry_run: bool = False,
        query: str = "",
        location: str = "",
        limit_per_search: int = 15,
    ) -> dict[str, int]:
        """Run LinkedIn Assist / Prefill workflow cleanly across configured searches."""
        defaults = self.cfg.get("default_searches", [{"query": "AI Engineer", "location": "Bengaluru, India"}])
        searches = [{"query": query, "location": location or "India"}] if query else defaults
        counts = {"prepared": 0, "external_handoff": 0, "skipped": 0}

        with sync_playwright() as p:
            context = self._launch_context(p)
            page = context.pages[0] if context.pages else context.new_page()
            try:
                for search in searches:
                    if self._should_stop() or counts["prepared"] >= self.session_cap:
                        break
                    jobs = self.search_jobs(
                        page,
                        query=search["query"],
                        location=search["location"],
                        limit=limit_per_search,
                    )
                    for job in jobs:
                        if self._should_stop() or counts["prepared"] >= self.session_cap:
                            break
                        enriched = self.extract_job_details(page, job)
                        res = self.prepare_application(page, enriched, dry_run=dry_run)
                        status = res.get("status", "")
                        if status in ("awaiting_review", "dry_run"):
                            counts["prepared"] += 1
                            self._emit(f"[LinkedIn] {status}: {job.title} @ {job.company}")
                        elif status == "external_handoff":
                            counts["external_handoff"] += 1
                            self._emit(f"[LinkedIn] External ATS queued: {job.title} @ {job.company}")
                        else:
                            counts["skipped"] += 1
                        self._random_delay()
            except LinkedInSafetyStop as exc:
                self._emit(f"[LinkedIn SAFETY STOP] {exc}", level=logging.WARNING)
            finally:
                try:
                    context.close()
                except Exception:
                    pass
        return counts
