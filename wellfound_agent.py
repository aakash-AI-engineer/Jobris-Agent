"""Playwright automation agent for Wellfound (wellfound.com/jobs) using a persistent profile."""

from __future__ import annotations

import logging
import random
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from playwright.sync_api import (
    BrowserContext,
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from config import (
    BASE_DIR,
    CANDIDATE_PROFILE,
    DAILY_APPLICATION_CAP,
    DEFAULT_NOTE_MAX_CHARS,
    DELAY_MAX_SECONDS,
    DELAY_MIN_SECONDS,
    EXTERNAL_ATS_DOMAINS,
    MAX_APPLICATIONS_PER_COMPANY,
    MAX_EXPERIENCE_YEARS,
    PLAYWRIGHT_PROFILE_DIR,
    RoleContext,
    TARGET_ROLE_KEYWORDS,
    TextareaField,
    USER_AGENT,
    VIEWPORT,
    WELLFOUND_SEARCH_URLS,
)
from db import DatabaseManager
from pitch_generator import PitchGenerationError, PitchGenerator

logger = logging.getLogger(__name__)

# Real Wellfound job posting URLs always contain /jobs/<numeric_id>-...
# (Excludes /jobs/home, /jobs/applications, /jobs/messages, /jobs/saved, etc.)
REAL_JOB_PATH_RE = re.compile(r"^/jobs/\d+(?:[-/]|$)")

# Exact modal containers (exclude HelpScout .BeaconContainer and --SubmitButton elements)
SLIDE_IN_MODAL_SELECTORS = [
    '[data-test="JobListingSlideIn"]',
    '[data-test="JobApplication-Modal"]',
    '.ReactModal__Content[role="dialog"]',
    '[role="dialog"]:not(.BeaconContainer)',
]

APPLICATION_MODAL_SELECTORS = [
    '[data-test="JobApplication-Modal"]',
    '[data-test="JobListingSlideIn"]:has(textarea)',
    '.ReactModal__Content[role="dialog"]:has(textarea)',
    '[role="dialog"]:not(.BeaconContainer):has(textarea)',
    '[data-test="JobListingSlideIn"]',
    '.ReactModal__Content[role="dialog"]',
]

# Apply trigger on a dedicated /jobs/<id> detail page (prioritize JobDetail header, never Recent Jobs)
DETAIL_APPLY_SELECTORS = [
    '[data-test="JobDetail"] button:has-text("Apply")',
    '[data-test="JobDetail"] a:has-text("Apply")',
    'main button:has-text("Apply")',
    'main a:has-text("Apply")',
    'button:has-text("Apply now")',
    'button:has-text("Apply")',
]

# Submit buttons inside Wellfound Slide-In or Application Modal
SUBMIT_BUTTON_SELECTORS = [
    'button[data-test="JobApplicationModal--SubmitButton"]',
    'button[data-test="JobDescriptionSlideIn--SubmitButton"]',
    '[data-test="JobApplication-Modal"] button[type="submit"]',
    '[data-test="JobListingSlideIn"] button[type="submit"]',
    '.ReactModal__Content[role="dialog"] button[type="submit"]',
    '[data-test="JobApplication-Modal"] button:has-text("Send application")',
    '.ReactModal__Content[role="dialog"] button:has-text("Submit")',
]

COVER_NOTE_CUE_RE = re.compile(
    r"(write a note to|what interests you|why are you interested|why do you want to work|"
    r"why is this role|note to|cover letter|cover note|about yourself|usernote|intro)",
    re.IGNORECASE,
)

SCREENING_CUE_RE = re.compile(
    r"(salary|compensation|ctc|expected|notice period|availability|years of|how many years|"
    r"experience with|relocate|visa|authoriz|portfolio|github|linkedin|website|link|"
    r"describe|tell us|explain|share your|\?)",
    re.IGNORECASE,
)


@dataclass
class DryRunDraft:
    """Structured dry-run output passed to the CLI reporter."""

    role_context: RoleContext
    cover_note: str
    screening_answers: dict[str, str]
    model_used: str
    submit_ready: bool
    blocking_reason: str | None = None


class WellfoundAgent:
    """CPU-friendly Playwright agent for Wellfound multi-role Easy Apply automation."""

    def __init__(
        self,
        db: DatabaseManager,
        pitch_generator: PitchGenerator,
        profile_dir: str | None = None,
        daily_cap: int = DAILY_APPLICATION_CAP,
        max_per_company: int = MAX_APPLICATIONS_PER_COMPANY,
        search_urls: list[str] | None = None,
        max_pages_per_url: int = 3,
        filter_relevant_only: bool = True,
        on_dry_run_draft: Callable[[DryRunDraft], None] | None = None,
        on_event: Callable[[str], None] | None = None,
        on_frame: Callable[[bytes], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.db = db
        self.pitch_generator = pitch_generator
        self.profile_dir = str(profile_dir or PLAYWRIGHT_PROFILE_DIR)
        self.daily_cap = daily_cap
        self.max_per_company = max_per_company
        self.search_urls = search_urls or WELLFOUND_SEARCH_URLS
        self.max_pages_per_url = max_pages_per_url
        self.filter_relevant_only = filter_relevant_only
        self.on_dry_run_draft = on_dry_run_draft
        self.on_event = on_event
        self.on_frame = on_frame
        self.stop_event = stop_event

    def _capture_frame(self, page: Page) -> None:
        """Capture lightweight JPEG frame of the active Chromium page for live UI streaming."""
        if self.on_frame is None:
            return
        try:
            data = page.screenshot(type="jpeg", quality=68, full_page=False, timeout=2500)
            self.on_frame(data)
        except Exception:
            pass

    def _emit(self, message: str, level: int = logging.INFO) -> None:
        logger.log(level, "%s", message)
        if self.on_event is not None:
            try:
                self.on_event(message)
            except Exception:
                pass

    def _should_stop(self) -> bool:
        return self.stop_event is not None and self.stop_event.is_set()

    def _launch_context(self, playwright, headless: bool = False) -> BrowserContext:
        """Launch Chromium with a persistent user data directory so login state is saved."""
        try:
            return playwright.chromium.launch_persistent_context(
                user_data_dir=self.profile_dir,
                headless=headless,
                slow_mo=80,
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
        except Exception as exc:
            if "ProcessSingleton" in str(exc) or "SingletonLock" in str(exc):
                raise RuntimeError(
                    "Another Wellfound browser or agent run is already using "
                    f"'{self.profile_dir}'. Close that Chromium window or terminal run first."
                ) from exc
            raise

    @staticmethod
    def _is_real_job_href(href: str) -> bool:
        """Return True only for real Wellfound job URLs (/jobs/<id>-...), never nav routes."""
        if not href:
            return False
        path = urlsplit(urljoin("https://wellfound.com", href)).path
        return bool(REAL_JOB_PATH_RE.match(path))

    @staticmethod
    def _normalize_job_url(raw_url: str) -> str:
        """Normalize Wellfound job URLs while preserving job_listing_slug/id when present."""
        full = urljoin("https://wellfound.com", raw_url)
        parts = urlsplit(full)
        qs = parse_qs(parts.query)
        clean_path = parts.path.rstrip("/")
        if "job_listing_slug" in qs and qs["job_listing_slug"]:
            slug = qs["job_listing_slug"][0]
            return f"{parts.scheme}://{parts.netloc}/jobs/{slug}"
        if "job_listing_id" in qs and qs["job_listing_id"]:
            query = urlencode({"job_listing_id": qs["job_listing_id"][0]})
            return f"{parts.scheme}://{parts.netloc}{clean_path}?{query}"
        return f"{parts.scheme}://{parts.netloc}{clean_path}"

    @staticmethod
    def _is_external_url(url: str) -> tuple[bool, str]:
        """Return (True, domain) if URL points outside wellfound.com or to a known ATS."""
        if not url:
            return False, ""
        parts = urlsplit(url)
        host = parts.netloc.lower()
        if not host:
            return False, ""
        if any(ats in host for ats in EXTERNAL_ATS_DOMAINS):
            return True, host
        if "wellfound.com" not in host and "angel.co" not in host:
            return True, host
        return False, ""

    @staticmethod
    def _first_visible(
        scope: Page | Locator,
        selectors: list[str],
        timeout_ms: int = 2500,
    ) -> Locator | None:
        """Return the first visible locator matching any selector in the list."""
        for sel in selectors:
            loc = scope.locator(sel).first
            try:
                if loc.count() > 0 and loc.is_visible(timeout=timeout_ms):
                    return loc
            except PlaywrightTimeoutError:
                continue
            except Exception:
                continue
        return None

    @staticmethod
    def _safe_text(locator: Locator | None, default: str = "") -> str:
        if locator is None:
            return default
        try:
            return re.sub(r"\s+", " ", locator.inner_text(timeout=2000)).strip()
        except Exception:
            return default

    @staticmethod
    def _extract_hiring_contact(text: str) -> str | None:
        """Parse hiring contact name if 'Write a note to <Name>' (or similar) appears."""
        patterns = [
            r"Write a note to[ \t]+([A-Z][A-Za-z.'-]+(?:[ \t]+[A-Z][A-Za-z.'-]+){0,2})",
            r"Note to[ \t]+([A-Z][A-Za-z.'-]+(?:[ \t]+[A-Z][A-Za-z.'-]+){0,2})",
        ]
        ignore_words = {"the", "team", "hiring", "company", "recruiter", "founder"}
        trailing_non_names = {"what", "why", "how", "tell", "describe", "share", "your", "please"}
        for pattern in patterns:
            match = re.search(pattern, text)
            if not match:
                continue
            candidate = match.group(1).strip(" .,:;-")
            candidate = re.split(r"[ \t]+at[ \t]+", candidate, maxsplit=1)[0].strip()
            parts = candidate.split()
            while parts and parts[-1].lower() in trailing_non_names:
                parts.pop()
            candidate = " ".join(parts)
            tokens = [t.lower() for t in parts]
            if candidate and not all(t in ignore_words for t in tokens):
                return candidate
        return None

    def _wait_for_modal_ready(
        self,
        page: Page,
        selectors: list[str] | None = None,
        timeout_ms: int = 4500,
    ) -> Locator | None:
        """Wait for the role slide-in or application modal to appear and finish rendering."""
        target_selectors = selectors or SLIDE_IN_MODAL_SELECTORS
        modal = self._first_visible(page, target_selectors, timeout_ms=timeout_ms)
        if modal is None:
            return None

        deadline = time.monotonic() + (timeout_ms / 1000.0)
        while time.monotonic() < deadline:
            preferred = self._first_visible(page, target_selectors, timeout_ms=300)
            if preferred is not None:
                modal = preferred
            text = self._safe_text(modal)
            has_content = (
                modal.locator('h1, h2, h3, [data-test*="JobTitle"]').count() > 0
                or modal.locator("textarea").count() > 0
            )
            if len(text) > 60 and has_content:
                return modal
            page.wait_for_timeout(200)
        return modal

    def _wait_for_application_modal(self, page: Page, timeout_ms: int = 4500) -> Locator | None:
        """Wait specifically for the Easy Apply form modal (with textarea or submit button)."""
        deadline = time.monotonic() + (timeout_ms / 1000.0)
        while time.monotonic() < deadline:
            for sel in APPLICATION_MODAL_SELECTORS[:4]:
                loc = page.locator(sel).first
                try:
                    if loc.count() > 0 and loc.is_visible(timeout=250):
                        return loc
                except Exception:
                    continue
            page.wait_for_timeout(200)
        return self._wait_for_modal_ready(page, selectors=APPLICATION_MODAL_SELECTORS, timeout_ms=1500)

    def _scrape_role_context(
        self,
        container: Page | Locator,
        job_url: str,
        fallback_company: str = "",
        fallback_summary: str = "",
        fallback_role: str = "",
    ) -> RoleContext:
        """Extract a complete RoleContext from an open modal or dedicated /jobs/<id> page."""
        role_title = ""
        for sel in ('[data-test*="JobTitle"]', "h1", "h2"):
            loc = container.locator(sel).first
            if loc.count() > 0:
                raw_title = self._safe_text(loc)
                if raw_title and not raw_title.lower().startswith("apply to"):
                    # Detail page <h1> often reads "<Role Title> at <Company>"
                    if " at " in raw_title:
                        role_title = raw_title.rsplit(" at ", 1)[0].strip()
                    else:
                        role_title = raw_title
                    break
        if not role_title or role_title.lower().startswith("apply to"):
            role_title = fallback_role or role_title or "AI/ML Role"

        company_name = ""
        for sel in (
            '[data-test="JobListingCompanyHeader"] a[href*="/company/"]',
            '[data-test="JobListingCompanyHeader"] span',
            '[data-test*="StartupName"]',
            'a[href*="/company/"]:not(:has-text("View"))',
        ):
            loc = container.locator(sel).first
            if loc.count() > 0:
                candidate = self._safe_text(loc)
                if candidate and candidate != role_title and not candidate.lower().startswith("view "):
                    company_name = candidate
                    break
        if not company_name:
            company_name = fallback_company or self._safe_text(container.locator("h3").first) or "Unknown Company"

        company_summary = ""
        for sel in (
            '[data-test="JobListingCompanyHeader"] p',
            '[data-test*="StartupTagline"]',
            '[data-test*="CompanyBio"]',
            '[data-test*="CompanyDescription"]',
            '[class*="tagline" i]',
        ):
            loc = container.locator(sel).first
            if loc.count() > 0:
                company_summary = self._safe_text(loc)
                if company_summary:
                    break
        if not company_summary:
            company_summary = fallback_summary

        job_description = ""
        for sel in (
            '[data-test="JobDetail"]',
            '[data-test*="JobDescription"]',
            '[class*="description" i]',
            "main",
        ):
            loc = container.locator(sel).first
            if loc.count() > 0:
                job_description = self._safe_text(loc)
                if len(job_description) > 60:
                    break
        if not job_description:
            job_description = (
                self._safe_text(container.locator("body").first)
                if isinstance(container, Page)
                else self._safe_text(container)
            )

        # Check BOTH visible modal/page text AND textarea placeholders for "Write a note to <Name>"
        try:
            raw_text = (
                container.locator("body").inner_text(timeout=2000)
                if isinstance(container, Page)
                else container.inner_text(timeout=2000)
            )
        except Exception:
            raw_text = ""

        hiring_contact_name = self._extract_hiring_contact(raw_text)
        if not hiring_contact_name:
            ta_count = min(container.locator("textarea").count(), 6)
            for idx in range(ta_count):
                try:
                    ph = container.locator("textarea").nth(idx).get_attribute("placeholder") or ""
                    hiring_contact_name = self._extract_hiring_contact(ph)
                    if hiring_contact_name:
                        break
                except Exception:
                    continue

        try:
            skills: list[str] = container.evaluate(
                """(root) => {
                    const doc = root.ownerDocument ? root : root.document || document;
                    const scope = root.querySelectorAll ? root : doc.body;
                    const headings = Array.from(scope.querySelectorAll('h1, h2, h3, h4, div, span, p'));
                    const skillsLabel = headings.find(el => el.innerText && el.innerText.trim() === 'Skills');
                    if (!skillsLabel) return [];
                    const containers = [
                        skillsLabel.nextElementSibling,
                        skillsLabel.parentElement,
                        skillsLabel.parentElement ? skillsLabel.parentElement.parentElement : null,
                    ].filter(Boolean);
                    for (const box of containers) {
                        const pills = Array.from(box.querySelectorAll('span, a, div'))
                            .map(el => (el.innerText || '').trim())
                            .filter(t => (
                                t && t !== 'Skills' && t.length <= 45
                                && !t.includes('\\n') && !/^about /i.test(t)
                            ));
                        if (pills.length > 0) {
                            return Array.from(new Set(pills)).slice(0, 20);
                        }
                    }
                    return [];
                }"""
            )
        except Exception:
            skills = []

        return RoleContext(
            job_url=job_url,
            company_name=company_name,
            company_summary=company_summary,
            role_title=role_title,
            skills=skills or [],
            hiring_contact_name=hiring_contact_name,
            job_description=job_description,
        )

    @staticmethod
    def _is_role_relevant(role_context: RoleContext) -> bool:
        """Check whether a role matches AI/ML/GenAI/Data/Backend-AI target keywords."""
        haystack = " ".join(
            [
                role_context.role_title,
                role_context.company_summary,
                " ".join(role_context.skills),
                role_context.job_description[:1400],
            ]
        ).lower()
        return any(kw in haystack for kw in TARGET_ROLE_KEYWORDS)

    @staticmethod
    def _exceeds_experience_slab(
        role_context: RoleContext,
        extra_text: str = "",
        max_years: int = MAX_EXPERIENCE_YEARS,
    ) -> str | None:
        """Return a reason string if the role demands > max_years (2-3 yr slab) or senior leadership."""
        title = (role_context.role_title or "").strip()
        senior_match = re.search(
            r"\b(senior|sr\.?|staff|principal|distinguished|architect|director|vp|vice\s+president|head\s+of|manager|cto|tech\s+lead|team\s+lead|lead\b|iii|iv)\b",
            title,
            re.IGNORECASE,
        )
        if senior_match:
            return f"senior title '{senior_match.group(1)}'"

        combined = "\n".join([title, role_context.job_description, extra_text])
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
            if any(noise in snippet for noise in ("in business", "established", "founded", "history", "company", "pto", "401k", "vesting")):
                continue
            if max_years < min_yrs <= 20:
                return f"requires {m.group(0).strip()} (> {max_years} yrs slab)"
        return None

    @staticmethod
    def _classify_textarea(
        label: str,
        placeholder: str,
        name: str,
        total_visible: int,
    ) -> str:
        """Classify a textarea as 'cover_note' or 'screening'."""
        combined = " ".join(part for part in (label, placeholder, name) if part).strip()
        if COVER_NOTE_CUE_RE.search(combined):
            return "cover_note"
        if SCREENING_CUE_RE.search(combined):
            return "screening"
        if total_visible == 1:
            return "cover_note"
        return "screening"

    def _inspect_textareas(
        self,
        modal: Locator,
    ) -> tuple[list[TextareaField], list[Locator]]:
        """Inspect ALL visible, enabled textareas inside the modal and capture metadata."""
        all_textareas = modal.locator("textarea")
        total = all_textareas.count()

        visible_items: list[tuple[dict, Locator]] = []
        for idx in range(total):
            loc = all_textareas.nth(idx)
            try:
                if not (loc.is_visible(timeout=500) and loc.is_enabled(timeout=500)):
                    continue
            except Exception:
                continue

            meta = loc.evaluate(
                """(el) => {
                    const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                    let labelText = '';
                    if (el.labels && el.labels.length > 0) {
                        labelText = Array.from(el.labels).map(l => clean(l.innerText)).join(' ');
                    }
                    if (!labelText && el.id) {
                        const explicitLabel = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                        if (explicitLabel) labelText = clean(explicitLabel.innerText);
                    }
                    if (!labelText && el.getAttribute('aria-labelledby')) {
                        const ids = el.getAttribute('aria-labelledby').split(/\\s+/);
                        labelText = ids.map(id => {
                            const node = document.getElementById(id);
                            return node ? clean(node.innerText) : '';
                        }).join(' ');
                    }
                    if (!labelText) {
                        labelText = clean(el.getAttribute('aria-label'));
                    }
                    // Walk up ancestors (up to 5 levels) because Wellfound wraps textareas in empty divs
                    if (!labelText) {
                        let cur = el.parentElement;
                        for (let depth = 0; depth < 5 && cur; depth++) {
                            if (cur.getAttribute('role') === 'dialog') break;
                            const clone = cur.cloneNode(true);
                            clone.querySelectorAll('textarea, input, select, button').forEach(n => n.remove());
                            const text = clean(clone.innerText);
                            if (text && text.length >= 3 && text.length <= 280) {
                                labelText = text;
                                break;
                            }
                            cur = cur.parentElement;
                        }
                    }
                    const rawMax = el.getAttribute('maxlength');
                    const parsedMax = rawMax ? parseInt(rawMax, 10) : null;
                    const ariaReq = el.getAttribute('aria-required') === 'true';
                    const requiredMarker = /\\*$|\\(required\\)/i.test(labelText);
                    return {
                        label: labelText,
                        placeholder: clean(el.getAttribute('placeholder')),
                        name: clean(el.getAttribute('name') || el.id),
                        maxlength: Number.isFinite(parsedMax) && parsedMax > 0 ? parsedMax : null,
                        required: Boolean(el.required || ariaReq || requiredMarker),
                    };
                }"""
            )
            visible_items.append((meta, loc))

        fields: list[TextareaField] = []
        locators: list[Locator] = []
        cover_note_assigned = False
        total_visible = len(visible_items)

        for v_idx, (meta, loc) in enumerate(visible_items):
            kind = self._classify_textarea(
                meta.get("label", ""),
                meta.get("placeholder", ""),
                meta.get("name", ""),
                total_visible,
            )
            if kind == "cover_note":
                if cover_note_assigned:
                    kind = "screening"
                else:
                    cover_note_assigned = True

            fields.append(
                TextareaField(
                    index=v_idx,
                    field_kind=kind,
                    label=meta.get("label", ""),
                    placeholder=meta.get("placeholder", ""),
                    name=meta.get("name", ""),
                    maxlength=meta.get("maxlength"),
                    required=bool(meta.get("required", False)),
                )
            )
            locators.append(loc)

        return fields, locators

    def _fill_textarea_native(self, page: Page, textarea: Locator, text: str) -> None:
        """Fill textarea using Playwright's native locator.fill() so React state updates cleanly."""
        textarea.scroll_into_view_if_needed(timeout=2000)
        textarea.click(timeout=2000)
        textarea.fill(text)
        page.wait_for_timeout(random.randint(250, 550))

        if textarea.input_value().strip() != text.strip():
            textarea.evaluate(
                """(el, value) => {
                    const setter = Object.getOwnPropertyDescriptor(
                        window.HTMLTextAreaElement.prototype, 'value'
                    ).set;
                    setter.call(el, value);
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                }""",
                text,
            )

    def _handle_standard_prompts(self, modal: Locator) -> None:
        """Answer common Wellfound Easy Apply radio, select, and link/numeric inputs."""
        # Auto-fill standard single-line inputs (GitHub, LinkedIn, Portfolio, Phone, Years of Exp)
        inputs = modal.locator('input:not([type="hidden"]):not([type="radio"]):not([type="checkbox"]):not([type="submit"])')
        in_count = min(inputs.count(), 12)
        for idx in range(in_count):
            inp = inputs.nth(idx)
            try:
                if not (inp.is_visible(timeout=300) and inp.is_enabled(timeout=300)):
                    continue
                if inp.input_value(timeout=300).strip():
                    continue
                meta = inp.evaluate(
                    """(el) => {
                        const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                        const lbl = (el.labels && el.labels[0] && clean(el.labels[0].innerText)) || '';
                        const ph = clean(el.getAttribute('placeholder'));
                        const nm = clean(el.getAttribute('name') || el.id);
                        return (lbl + ' ' + ph + ' ' + nm).toLowerCase();
                    }"""
                )
                inp_type = (inp.get_attribute("type") or "text").lower()
                if "github" in meta:
                    inp.fill(CANDIDATE_PROFILE.github_url)
                elif "linkedin" in meta:
                    inp.fill(CANDIDATE_PROFILE.linkedin_url)
                elif any(k in meta for k in ("portfolio", "website", "personal site")):
                    inp.fill(CANDIDATE_PROFILE.portfolio_url)
                elif "phone" in meta or inp_type == "tel":
                    inp.fill(CANDIDATE_PROFILE.phone)
                elif any(k in meta for k in ("years of", "experience")) and inp_type == "number":
                    inp.fill("2")
            except Exception:
                continue

        prompt_groups = modal.locator("fieldset, [data-test*='Question'], div:has(> label)")
        count = min(prompt_groups.count(), 15)
        for idx in range(count):
            group = prompt_groups.nth(idx)
            group_text = self._safe_text(group).lower()
            if not group_text:
                continue

            wants_yes = (
                ("authoriz" in group_text or "eligible" in group_text or "visa" in group_text)
                and CANDIDATE_PROFILE.work_authorized_india
            ) or (
                (
                    "relocat" in group_text
                    or "bengaluru" in group_text
                    or "chennai" in group_text
                    or "onsite" in group_text
                )
                and CANDIDATE_PROFILE.willing_to_relocate
            )

            if wants_yes:
                yes_option = group.locator(
                    'label:has-text("Yes"), button:has-text("Yes"), input[value="true"], input[value="yes" i]'
                ).first
                if yes_option.count() > 0:
                    try:
                        yes_option.click(timeout=1500)
                    except Exception:
                        pass

                select_el = group.locator("select").first
                if select_el.count() > 0:
                    try:
                        select_el.select_option(label="Yes")
                    except Exception:
                        pass

    def _find_unhandled_required_fields(self, modal: Locator) -> list[str]:
        """Inspect visible required inputs/selects/radios in the modal that remain empty."""
        try:
            missing: list[str] = modal.evaluate(
                """(root) => {
                    const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                    const isVisible = (el) => {
                        const style = window.getComputedStyle(el);
                        return style.display !== 'none' && style.visibility !== 'hidden' && el.offsetParent !== null;
                    };
                    const missingLabels = [];
                    const checkedRadioNames = new Set();
                    root.querySelectorAll('input[type="radio"]:checked').forEach(r => {
                        if (r.name) checkedRadioNames.add(r.name);
                    });

                    const controls = root.querySelectorAll('input, select, textarea');
                    for (const el of controls) {
                        if (el.disabled || !isVisible(el)) continue;
                        const type = (el.getAttribute('type') || '').toLowerCase();
                        if (type === 'hidden' || type === 'submit' || type === 'button') continue;
                        const label = clean(
                            (el.labels && el.labels[0] && el.labels[0].innerText)
                            || el.getAttribute('aria-label')
                            || el.getAttribute('placeholder')
                            || el.name
                            || el.tagName
                        );
                        const containerText = clean((el.closest('fieldset, [data-test*="Question"], div') || {}).innerText || '');
                        const isReq = (
                            el.required
                            || el.getAttribute('aria-required') === 'true'
                            || /\\*$|\\(required\\)/i.test(label)
                            || /\\*\\s*$/.test(containerText.split('\\n')[0] || '')
                        );
                        if (!isReq) continue;

                        let empty = false;
                        if (type === 'radio') {
                            empty = el.name ? !checkedRadioNames.has(el.name) : !el.checked;
                        } else if (type === 'checkbox') {
                            empty = !el.checked;
                        } else {
                            empty = !clean(el.value);
                        }
                        if (empty && label && !missingLabels.includes(label)) {
                            missingLabels.push(label);
                        }
                    }
                    return missingLabels;
                }"""
            )
            return missing or []
        except Exception:
            return []

    def _check_submit_readiness(
        self,
        page: Page,
        modal: Locator,
    ) -> tuple[Locator | None, str | None]:
        """Verify Submit button is present, enabled, and no constraint/field blocks submission."""
        modal_text = self._safe_text(modal).lower()
        if "not accepting applications from your current location" in modal_text:
            return None, "Company not accepting applications from current location/timezone"

        missing_fields = self._find_unhandled_required_fields(modal)
        # Search inside the modal first so background "Recent Jobs" buttons are never matched
        submit_btn = self._first_visible(modal, SUBMIT_BUTTON_SELECTORS, timeout_ms=2000)
        if submit_btn is None:
            submit_btn = self._first_visible(page, SUBMIT_BUTTON_SELECTORS, timeout_ms=1000)

        if submit_btn is None:
            if missing_fields:
                return None, f"Submit button missing; unhandled required fields: {', '.join(missing_fields)}"
            return None, "Submit button not found (custom multi-step or unhandled form)"

        try:
            enabled = submit_btn.is_enabled(timeout=1500)
        except Exception:
            enabled = False

        if not enabled:
            if missing_fields:
                return submit_btn, (
                    f"Submit button disabled; unhandled required fields: {', '.join(missing_fields)}"
                )
            return submit_btn, "Submit button disabled after filling detected fields"

        if missing_fields:
            return submit_btn, f"Unhandled required fields remaining: {', '.join(missing_fields)}"

        return submit_btn, None

    def _close_modal(self, page: Page) -> None:
        """Close any currently open Wellfound slide-in or application modals."""
        for _ in range(3):
            close_btn = self._first_visible(
                page,
                [
                    'button:has-text("Back to jobs")',
                    '[data-test="JobApplication-Modal"] [data-test*="close" i]',
                    '[data-test="JobApplication-Modal"] button:has-text("Cancel")',
                    '.ReactModal__Content[role="dialog"] [data-test="closeButton"]',
                    '[data-test="closeButton"]',
                    '[data-test="JobListingSlideIn"] button[aria-label*="Close" i]',
                    '.ReactModal__Content[role="dialog"] button[aria-label*="Close" i]',
                    '.ReactModal__Content[role="dialog"] button:has-text("Cancel")',
                ],
                timeout_ms=700,
            )
            if close_btn is not None:
                try:
                    close_btn.scroll_into_view_if_needed(timeout=1000)
                    close_btn.click(timeout=1500, force=True)
                    page.wait_for_timeout(450)
                except Exception:
                    pass
            elif self._first_visible(page, SLIDE_IN_MODAL_SELECTORS, timeout_ms=300) is not None:
                page.keyboard.press("Escape")
                page.wait_for_timeout(450)

            overlay = page.locator(".ReactModal__Overlay").first
            try:
                if overlay.count() == 0 or not overlay.is_visible(timeout=300):
                    return
            except Exception:
                return

        # If JobListingSlideIn pushed ?job_listing_slug=..., browser Back closes the modal cleanly
        if "job_listing_slug=" in page.url:
            try:
                page.go_back(wait_until="domcontentloaded", timeout=15000)
                page.wait_for_timeout(600)
                overlay = page.locator(".ReactModal__Overlay").first
                if overlay.count() == 0 or not overlay.is_visible(timeout=300):
                    return
            except Exception:
                pass

        # Last-resort backdrop click on the outer overlay edge
        overlay = page.locator(".ReactModal__Overlay").first
        try:
            if overlay.count() > 0 and overlay.is_visible(timeout=300):
                overlay.click(position={"x": 15, "y": 15}, force=True)
                page.wait_for_timeout(400)
        except Exception:
            pass

    def _confirm_submission(
        self,
        page: Page,
        timeout_seconds: float = 8.0,
    ) -> bool:
        """Wait up to 8s to confirm either modal closure or an Applied state/toast."""
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            overlay = page.locator(".ReactModal__Overlay").first
            modal = self._first_visible(page, APPLICATION_MODAL_SELECTORS[:4], timeout_ms=250)
            try:
                overlay_gone = overlay.count() == 0 or not overlay.is_visible(timeout=200)
            except Exception:
                overlay_gone = True
            if overlay_gone and modal is None:
                return True

            # Check for explicit Applied button state, post-submit confirmation modal, or toast
            applied_el = self._first_visible(
                page,
                [
                    'button:has-text("Applied")',
                    'button:has-text("Back to jobs")',
                    'button:has-text("Undo")',
                    '[role="status"]:has-text("Applied")',
                    'text=/you applied to|your application to .* will be sent|application sent|thank you for applying|you have applied/i',
                ],
                timeout_ms=200,
            )
            if applied_el is not None:
                return True
            page.wait_for_timeout(300)
        return False

    def _save_debug_screenshot(self, page: Page, company: str, role: str) -> str:
        """Save a PNG screenshot under ./debug_shots/ when submission confirmation fails."""
        debug_dir = BASE_DIR / "debug_shots"
        debug_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "_", f"{company}_{role}".lower()).strip("_")[:48]
        ts = int(time.time())
        shot_path = debug_dir / f"unconfirmed_{ts}_{slug or 'role'}.png"
        try:
            page.screenshot(path=str(shot_path), full_page=False)
        except Exception as exc:
            logger.warning("Failed to save debug screenshot: %s", exc)
        return str(shot_path)

    def _random_delay(self) -> None:
        delay = random.uniform(DELAY_MIN_SECONDS, DELAY_MAX_SECONDS)
        self._emit(f"Waiting {delay:.1f}s before next role...")
        end_at = time.monotonic() + delay
        while time.monotonic() < end_at:
            if self._should_stop():
                break
            time.sleep(min(0.25, max(0.0, end_at - time.monotonic())))

    def _expand_company_cards(self, page: Page) -> None:
        """Expand 'View all X jobs' / 'Show X more' buttons inside multi-role company cards."""
        expand_buttons = page.locator("button, a").filter(
            has_text=re.compile(r"(view all \d+ jobs|show \d+ more|more jobs)", re.IGNORECASE)
        )
        count = min(expand_buttons.count(), 25)
        for idx in range(count):
            btn = expand_buttons.nth(idx)
            try:
                if btn.is_visible(timeout=500):
                    href = btn.get_attribute("href")
                    if not href:
                        btn.click(timeout=1500)
                        page.wait_for_timeout(300)
            except Exception:
                continue

    def _collect_role_targets(self, page: Page) -> list[dict[str, str | int]]:
        """Collect descriptors for EVERY real role link (/jobs/<digits>-...) on the page."""
        cards = page.locator('[data-test="StartupResult"]')
        card_count = cards.count()
        targets: list[dict[str, str | int]] = []
        seen_urls: set[str] = set()

        if card_count > 0:
            for c_idx in range(card_count):
                card = cards.nth(c_idx)
                card_company = self._safe_text(
                    card.locator('a[href*="/company/"] >> nth=-1').first
                ) or self._safe_text(card.locator('[data-test*="StartupName"], h2').first)
                card_summary = self._safe_text(
                    card.locator('[data-test*="StartupTagline"], span[class*="tagline" i]').first
                )

                anchors = card.locator("a[href]")
                a_count = anchors.count()
                for a_idx in range(a_count):
                    trig = anchors.nth(a_idx)
                    try:
                        href = trig.get_attribute("href") or ""
                    except Exception:
                        continue
                    if not self._is_real_job_href(href):
                        continue
                    job_url = self._normalize_job_url(href)
                    if job_url in seen_urls:
                        continue
                    seen_urls.add(job_url)

                    # Role title is usually the first line of the anchor text
                    raw_text = self._safe_text(trig)
                    role_hint = raw_text.split("\n")[0].strip() if raw_text else ""
                    targets.append(
                        {
                            "mode": "card",
                            "card_idx": c_idx,
                            "href": href,
                            "job_url": job_url,
                            "role_hint": role_hint,
                            "company_hint": card_company,
                            "summary_hint": card_summary,
                        }
                    )
            return targets

        # Layout B (/role/l/... directory pages): gather real /jobs/<digits> links + card hints
        raw_links = page.evaluate(
            """() => {
                const results = [];
                const anchors = Array.from(document.querySelectorAll('a[href]'));
                for (const a of anchors) {
                    const href = a.getAttribute('href') || '';
                    if (!/^\\/jobs\\/\\d+/.test(href) && !/^https:\\/\\/wellfound\\.com\\/jobs\\/\\d+/.test(href)) {
                        continue;
                    }
                    const card = a.closest('div.border, div[class*="rounded"]');
                    const compLink = card ? card.querySelector('a[href*="/company/"]:not(:empty)') : null;
                    const roleText = (a.innerText || '').replace(/\\s+/g, ' ').trim();
                    const compText = compLink ? (compLink.innerText || '').replace(/\\s+/g, ' ').trim() : '';
                    results.push({ href, roleText, compText });
                }
                return results;
            }"""
        )
        for item in raw_links:
            href = item.get("href", "")
            if not self._is_real_job_href(href):
                continue
            job_url = self._normalize_job_url(href)
            if job_url in seen_urls:
                continue
            seen_urls.add(job_url)
            targets.append(
                {
                    "mode": "detail",
                    "card_idx": -1,
                    "href": href,
                    "job_url": job_url,
                    "role_hint": item.get("roleText", ""),
                    "company_hint": item.get("compText", ""),
                    "summary_hint": "",
                }
            )
        return targets

    def _return_to_search_page(self, page: Page, search_url: str) -> None:
        """Ensure the browser is back on search_url after visiting a dedicated /jobs/<id> page."""
        current_base = self._normalize_job_url(page.url)
        target_base = self._normalize_job_url(search_url)
        if current_base != target_base:
            page.goto(search_url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(1800)

    def login_mode(self, interactive_stdin: bool = True) -> None:
        """Open a visible persistent browser so the user can sign in / solve CAPTCHA once."""
        self._emit(f"Launching persistent browser at {self.profile_dir} for manual login...")
        with sync_playwright() as p:
            context = self._launch_context(p, headless=False)
            page = context.pages[0] if context.pages else context.new_page()
            page.goto("https://wellfound.com/login", wait_until="domcontentloaded")
            if interactive_stdin:
                print(
                    "\n[LOGIN MODE]\n"
                    "1. Log in to your Wellfound account in the opened Chromium window.\n"
                    "2. Complete any 2FA or CAPTCHA prompts.\n"
                    "3. Once you see your Wellfound feed/jobs page, return here and press ENTER "
                    "(or simply close the browser window).\n",
                    flush=True,
                )
                stop_wait = threading.Event()

                def _wait_enter() -> None:
                    try:
                        input()
                    except Exception:
                        pass
                    stop_wait.set()

                threading.Thread(target=_wait_enter, daemon=True).start()
                while not stop_wait.is_set() and not self._should_stop():
                    if not context.pages:
                        break
                    try:
                        page.wait_for_timeout(400)
                    except Exception:
                        break
            else:
                self._emit("Login window opened. Close the Chromium window after signing in.")
                while not self._should_stop():
                    if not context.pages:
                        break
                    try:
                        page.wait_for_timeout(400)
                    except Exception:
                        break
            try:
                context.close()
            except Exception:
                pass
        self._emit(f"Login session saved to {self.profile_dir}.")

    def _process_role(
        self,
        page: Page,
        context: BrowserContext,
        target: dict[str, str | int],
        search_url: str,
        dry_run: bool,
    ) -> bool:
        """Process one individual role. Returns True if a live application was submitted."""
        raw_href = str(target["href"])
        job_url = str(target["job_url"])

        if self.db.should_skip(job_url, dry_run=dry_run):
            logger.debug("Skipping already-tracked job: %s", job_url)
            return False

        # Open the role either via in-page SlideIn (/jobs cards) or direct navigation (/role/l/...)
        modal: Locator | None = None
        if target["mode"] == "card":
            link = page.locator(f'a[href="{raw_href}"]').first
            try:
                link.scroll_into_view_if_needed(timeout=3000)
                link.click(timeout=5000)
            except Exception as exc:
                logger.warning("Could not click role link %s: %s", raw_href, exc)
                return False
            page.wait_for_timeout(1200)
            modal = self._wait_for_modal_ready(page, timeout_ms=4500)
        else:
            logger.info("Opening role page: %s", job_url)
            page.goto(job_url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(2000)
            modal = self._wait_for_modal_ready(page, timeout_ms=1500)

        # Scrape initial RoleContext from modal (if SlideIn opened) or full detail page
        prelim_container: Page | Locator = modal if modal is not None else page
        prelim_ctx = self._scrape_role_context(
            container=prelim_container,
            job_url=job_url,
            fallback_company=str(target["company_hint"]),
            fallback_summary=str(target["summary_hint"]),
            fallback_role=str(target["role_hint"]),
        )

        # Filter out clearly unrelated non-AI roles when browsing broad search feeds
        if self.filter_relevant_only and not self._is_role_relevant(prelim_ctx):
            self._emit(
                f"Skipping non-AI/ML role: {prelim_ctx.role_title} at {prelim_ctx.company_name}"
            )
            if modal is not None:
                self._close_modal(page)
            else:
                self._return_to_search_page(page, search_url)
            return False

        # Enforce 0-3 year experience slab & non-senior title filter
        exp_block = self._exceeds_experience_slab(prelim_ctx)
        if exp_block:
            self._emit(
                f"Skipping {prelim_ctx.role_title} at {prelim_ctx.company_name} — exceeds 2-3 yr experience slab ({exp_block})."
            )
            if modal is not None:
                self._close_modal(page)
            else:
                self._return_to_search_page(page, search_url)
            return False

        # Enforce per-company application cap before applying or calling the LLM
        company_applied = self.db.count_applied_for_company(prelim_ctx.company_name)
        if company_applied >= self.max_per_company:
            logger.info(
                "Skipping %s at %s — per-company cap reached (%d/%d).",
                prelim_ctx.role_title,
                prelim_ctx.company_name,
                company_applied,
                self.max_per_company,
            )
            if modal is not None:
                self._close_modal(page)
            else:
                self._return_to_search_page(page, search_url)
            return False

        # Inside JobListingSlideIn (on /jobs), the form is inline; wait briefly for its Submit/textarea
        is_slide_in = modal is not None and (
            modal.locator('[data-test="JobDescriptionSlideIn--SubmitButton"]').count() > 0
            or modal.locator('[data-test="JobListingCompanyHeader"]').count() > 0
            or page.locator('[data-test="JobListingSlideIn"]').count() > 0
        )
        if is_slide_in and modal is not None:
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if (
                    modal.locator("textarea").count() > 0
                    or modal.locator('button[data-test="JobDescriptionSlideIn--SubmitButton"]').count() > 0
                    or modal.locator('a[target="_blank"]:has-text("Apply")').count() > 0
                ):
                    break
                page.wait_for_timeout(200)

            # Check if this SlideIn role uses an external ATS Apply link instead of native Easy Apply
            if (
                modal.locator("textarea").count() == 0
                and modal.locator('button[data-test="JobDescriptionSlideIn--SubmitButton"]').count() == 0
            ):
                ext_link = modal.locator('a:has-text("Apply")').first
                if ext_link.count() > 0:
                    href = ext_link.get_attribute("href") or ""
                    is_ext, ext_host = self._is_external_url(href)
                    if is_ext or (ext_link.get_attribute("target") or "").lower() == "_blank":
                        reason = f"External ATS redirect ({ext_host or 'target=_blank'})"
                        logger.info("Logging to manual_review: %s | %s", job_url, reason)
                        self.db.log_manual_review(
                            job_url, prelim_ctx.company_name, prelim_ctx.role_title, reason
                        )
                        self._close_modal(page)
                        return False

        has_inline_form = is_slide_in or (
            modal is not None
            and (
                modal.locator("textarea").count() > 0
                or modal.locator('button[data-test="JobDescriptionSlideIn--SubmitButton"]').count() > 0
            )
        )
        if not has_inline_form:
            trigger_scope: Page | Locator = modal if modal is not None else page
            apply_btn = self._first_visible(trigger_scope, DETAIL_APPLY_SELECTORS, timeout_ms=3000)
            if apply_btn is None:
                logger.info("No Apply button found (possibly already applied) for %s.", job_url)
                if modal is not None:
                    self._close_modal(page)
                else:
                    self._return_to_search_page(page, search_url)
                return False

            btn_text = self._safe_text(apply_btn).lower()
            if "applied" in btn_text:
                logger.info("Already marked Applied on Wellfound: %s", job_url)
                if modal is not None:
                    self._close_modal(page)
                else:
                    self._return_to_search_page(page, search_url)
                return False

            target_attr = (apply_btn.get_attribute("target") or "").lower()
            btn_href = apply_btn.get_attribute("href") or ""
            is_ext, ext_host = self._is_external_url(btn_href)
            if target_attr == "_blank" or is_ext:
                reason = f"External ATS redirect ({ext_host or 'target=_blank'})"
                logger.info("Logging to manual_review: %s | %s", job_url, reason)
                self.db.log_manual_review(
                    job_url, prelim_ctx.company_name, prelim_ctx.role_title, reason
                )
                if modal is not None:
                    self._close_modal(page)
                else:
                    self._return_to_search_page(page, search_url)
                return False

            popup_page = None
            try:
                with context.expect_page(timeout=2500) as popup_info:
                    apply_btn.click(timeout=4000)
                popup_page = popup_info.value
            except PlaywrightTimeoutError:
                pass

            if popup_page is not None:
                popup_url = popup_page.url
                _, ext_host = self._is_external_url(popup_url)
                reason = f"External ATS tab opened ({ext_host or popup_url})"
                logger.info("Logging to manual_review: %s | %s", job_url, reason)
                self.db.log_manual_review(
                    job_url, prelim_ctx.company_name, prelim_ctx.role_title, reason
                )
                popup_page.close()
                if modal is not None:
                    self._close_modal(page)
                else:
                    self._return_to_search_page(page, search_url)
                return False

            is_nav_ext, nav_host = self._is_external_url(page.url)
            if is_nav_ext:
                reason = f"External ATS navigation ({nav_host})"
                logger.info("Logging to manual_review: %s | %s", job_url, reason)
                self.db.log_manual_review(
                    job_url, prelim_ctx.company_name, prelim_ctx.role_title, reason
                )
                self._return_to_search_page(page, search_url)
                return False

            page.wait_for_timeout(1200)

        active_modal = self._wait_for_application_modal(page, timeout_ms=4500)
        is_nav_ext, nav_host = self._is_external_url(page.url)
        if is_nav_ext:
            reason = f"External ATS navigation ({nav_host})"
            logger.info("Logging to manual_review: %s | %s", job_url, reason)
            self.db.log_manual_review(
                job_url, prelim_ctx.company_name, prelim_ctx.role_title, reason
            )
            self._return_to_search_page(page, search_url)
            return False

        if active_modal is None:
            reason = "Application modal did not open after clicking Apply"
            logger.warning("%s for %s; logging to manual_review.", reason, job_url)
            self.db.log_manual_review(
                job_url, prelim_ctx.company_name, prelim_ctx.role_title, reason
            )
            self._return_to_search_page(page, search_url)
            return False

        role_context = self._scrape_role_context(
            container=active_modal,
            job_url=job_url,
            fallback_company=prelim_ctx.company_name,
            fallback_summary=prelim_ctx.company_summary,
            fallback_role=prelim_ctx.role_title,
        )
        if len(prelim_ctx.job_description) > len(role_context.job_description):
            role_context.job_description = prelim_ctx.job_description
        if prelim_ctx.hiring_contact_name and not role_context.hiring_contact_name:
            role_context.hiring_contact_name = prelim_ctx.hiring_contact_name

        # Check early for experience slab (> 3 years) exposed inside SlideIn/modal details
        active_modal_text = self._safe_text(active_modal)
        modal_exp_block = self._exceeds_experience_slab(role_context, extra_text=active_modal_text)
        if modal_exp_block:
            self._emit(
                f"Skipping {role_context.role_title} at {role_context.company_name} — exceeds 2-3 yr experience slab ({modal_exp_block})."
            )
            self._close_modal(page)
            if target["mode"] != "card":
                self._return_to_search_page(page, search_url)
            return False

        # Check early for hard location/timezone rejection banners before invoking the LLM
        active_modal_text = active_modal_text.lower()
        pre_block_reason: str | None = None
        if "not accepting applications from your current location" in active_modal_text:
            pre_block_reason = "Company not accepting applications from current location/timezone"
        elif "your primary location is too broad" in active_modal_text:
            pre_block_reason = (
                "Wellfound profile location is too broad ('India'); update profile to Bengaluru/Chennai"
            )

        fields, field_locators = self._inspect_textareas(active_modal)
        role_context.textareas = fields

        cover_note_text = ""
        screening_answers: dict[str, str] = {}
        model_used = self.pitch_generator.config.model

        if pre_block_reason is None:
            self._capture_frame(page)
            fit = self.pitch_generator.analyze_role_fit(role_context)
            self._emit(
                f"Fit {fit.score}/100 ({fit.verdict}) for {role_context.role_title} @ "
                f"{role_context.company_name} · matched: {', '.join(fit.matched_skills[:6]) or 'n/a'}"
                + (f" · gaps: {', '.join(fit.missing_skills[:4])}" if fit.missing_skills else "")
            )
            try:
                for field, loc in zip(fields, field_locators):
                    max_chars = field.effective_max_chars(DEFAULT_NOTE_MAX_CHARS)
                    if field.field_kind == "cover_note":
                        result = self.pitch_generator.draft_cover_note(
                            role_context=role_context,
                            max_chars=max_chars,
                        )
                        cover_note_text = result.pitch
                        model_used = result.model_used
                    else:
                        question_text = field.prompt_summary()
                        learned = self.db.find_learned_qa(question_text)
                        if learned and (
                            learned.get("source") == "user"
                            or len(str(learned.get("answer", ""))) <= max_chars
                        ):
                            ans_text = str(learned["answer"])[:max_chars].strip()
                            self.db.increment_learned_qa_usage(int(learned["id"]))
                            screening_answers[question_text] = ans_text
                            self._emit(
                                f"Reused learned QA ({learned.get('source')}) for: {question_text[:60]}"
                            )
                            self._fill_textarea_native(page, loc, ans_text)
                            continue

                        result = self.pitch_generator.answer_screening_question(
                            question_text=question_text,
                            role_context=role_context,
                            max_chars=max_chars,
                        )
                        screening_answers[question_text] = result.pitch
                        model_used = result.model_used
                        self.db.upsert_learned_qa(question_text, result.pitch, source="llm")

                    self._fill_textarea_native(page, loc, result.pitch)
            except PitchGenerationError as exc:
                logger.error(
                    "LLM generation failed for %s (%s): %s — logging to manual_review.",
                    role_context.role_title,
                    role_context.company_name,
                    exc,
                )
                self.db.log_manual_review(
                    job_url,
                    role_context.company_name,
                    role_context.role_title,
                    "llm_unavailable",
                )
                self._close_modal(page)
                if target["mode"] != "card":
                    self._return_to_search_page(page, search_url)
                return False

            self._handle_standard_prompts(active_modal)
            self._capture_frame(page)

        submit_btn, blocking_reason = self._check_submit_readiness(page, active_modal)
        if pre_block_reason is not None:
            blocking_reason = pre_block_reason

        if dry_run:
            if self.on_dry_run_draft is not None:
                self.on_dry_run_draft(
                    DryRunDraft(
                        role_context=role_context,
                        cover_note=cover_note_text,
                        screening_answers=screening_answers,
                        model_used=model_used,
                        submit_ready=blocking_reason is None,
                        blocking_reason=blocking_reason,
                    )
                )

            if blocking_reason is not None:
                self.db.log_manual_review(
                    job_url,
                    role_context.company_name,
                    role_context.role_title,
                    blocking_reason,
                )
            else:
                self.db.log_applied_job(
                    job_url=job_url,
                    company=role_context.company_name,
                    role=role_context.role_title,
                    pitch_used=cover_note_text,
                    status="dry_run",
                    screening_answers=screening_answers,
                )
            self._close_modal(page)
            if target["mode"] != "card":
                self._return_to_search_page(page, search_url)
            self._random_delay()
            return False

        # Live submission path
        if blocking_reason is not None or submit_btn is None:
            reason = blocking_reason or "Submit button blocked"
            logger.warning(
                "Cannot submit %s at %s (%s) — logging to manual_review.",
                role_context.role_title,
                role_context.company_name,
                reason,
            )
            self.db.log_manual_review(
                job_url,
                role_context.company_name,
                role_context.role_title,
                reason,
            )
            self._close_modal(page)
            if target["mode"] != "card":
                self._return_to_search_page(page, search_url)
            return False

        submit_btn.click(timeout=4000)
        confirmed = self._confirm_submission(page, timeout_seconds=8.0)
        self._capture_frame(page)
        if not confirmed:
            shot_path = self._save_debug_screenshot(
                page, role_context.company_name, role_context.role_title
            )
            self._emit(
                f"Submission unconfirmed after 8s for {role_context.role_title} at "
                f"{role_context.company_name}; saved {shot_path} and queued manual_review.",
                level=logging.WARNING,
            )
            self.db.log_manual_review(
                job_url,
                role_context.company_name,
                role_context.role_title,
                "submit_unconfirmed",
            )
            self._close_modal(page)
            if target["mode"] != "card":
                self._return_to_search_page(page, search_url)
            return False

        self.db.log_applied_job(
            job_url=job_url,
            company=role_context.company_name,
            role=role_context.role_title,
            pitch_used=cover_note_text,
            status="applied",
            screening_answers=screening_answers,
        )
        self._close_modal(page)
        if target["mode"] != "card":
            self._return_to_search_page(page, search_url)
        self._random_delay()
        return True

    def _find_next_page_url(self, page: Page) -> str | None:
        """Return next pagination URL on /role/l/... pages if present."""
        next_link = self._first_visible(
            page,
            [
                'a[rel="next"]',
                'nav a:has-text("Next")',
                'a:has-text("Next")',
            ],
            timeout_ms=1000,
        )
        if next_link is not None:
            href = next_link.get_attribute("href") or ""
            if href:
                return urljoin("https://wellfound.com", href)
        return None

    def run(self, dry_run: bool = False) -> None:
        """Execute multi-page Wellfound role discovery and Easy Apply workflow."""
        already_applied_today = self.db.get_today_applied_count()
        if not dry_run and already_applied_today >= self.daily_cap:
            self._emit(
                f"Daily application cap reached ({already_applied_today}/{self.daily_cap}). Stopping."
            )
            return

        # Fast pre-flight LLM check so slow/misconfigured endpoints surface immediately
        ok, msg, _ = self.pitch_generator.health_check(timeout_seconds=10.0)
        if ok:
            self._emit(f"LLM ready: {msg}")
        elif self.pitch_generator.allow_fallback:
            if any(code in msg for code in ("401", "402", "403")):
                self.pitch_generator._auth_failed = True
            self._emit(
                f"LLM unavailable ({msg}); running cleanly with grounded resume-module fallback.",
                level=logging.WARNING,
            )
        else:
            self._emit(f"LLM preflight check warning: {msg}", level=logging.WARNING)

        session_applied = 0
        self._emit(
            f"Starting Wellfound agent (mode={'DRY-RUN' if dry_run else 'LIVE'}, "
            f"applied_today={already_applied_today}/{self.daily_cap}, "
            f"max_per_company={self.max_per_company})."
        )

        with sync_playwright() as p:
            context = self._launch_context(p, headless=False)
            page = context.pages[0] if context.pages else context.new_page()

            try:
                for base_url in self.search_urls:
                    if self._should_stop():
                        self._emit("Stop requested. Ending run cleanly.")
                        break

                    current_url: str | None = base_url
                    page_num = 1

                    while current_url and page_num <= self.max_pages_per_url:
                        if self._should_stop():
                            break
                        if not dry_run and (already_applied_today + session_applied) >= self.daily_cap:
                            break

                        self._emit(f"Navigating to search page {page_num}: {current_url}")
                        page.goto(current_url, wait_until="domcontentloaded", timeout=45000)
                        page.wait_for_timeout(2000)
                        self._capture_frame(page)

                        # Scroll through lazy-loaded cards on the current page
                        for _ in range(5):
                            if self._should_stop():
                                break
                            page.mouse.wheel(0, 1000)
                            page.wait_for_timeout(700)

                        self._expand_company_cards(page)
                        targets = self._collect_role_targets(page)
                        self._emit(f"Discovered {len(targets)} individual role links on page {page_num}.")

                        for target in targets:
                            if self._should_stop():
                                self._emit("Stop requested. Ending run cleanly.")
                                break
                            if not dry_run and (already_applied_today + session_applied) >= self.daily_cap:
                                self._emit(f"Daily cap ({self.daily_cap}) reached. Ending run.")
                                break

                            self._emit(
                                f"Inspecting: {target.get('role_hint') or target['job_url']} "
                                f"({target.get('company_hint') or 'Wellfound'})"
                            )
                            submitted = self._process_role(
                                page=page,
                                context=context,
                                target=target,
                                search_url=current_url,
                                dry_run=dry_run,
                            )
                            if submitted:
                                session_applied += 1
                                self._emit(
                                    f"Applied ({already_applied_today + session_applied}/{self.daily_cap} today): "
                                    f"{target['role_hint']} at {target['company_hint']}"
                                )

                        next_url = self._find_next_page_url(page)
                        if next_url and next_url != current_url and not self._should_stop():
                            current_url = next_url
                            page_num += 1
                        else:
                            break
            finally:
                try:
                    context.close()
                except Exception:
                    pass
                self._emit("Wellfound agent finished.")
