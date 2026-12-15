"""Tailored cover-note and screening-question generator grounded in sanitized resume."""

from __future__ import annotations

import logging
import random
import re
import time
from typing import Any

from openai import APIStatusError, OpenAI, RateLimitError
from pydantic import BaseModel

from config import (
    CANDIDATE_PROFILE,
    DEFAULT_NOTE_MAX_CHARS,
    EXPERIENCE_MODULES,
    LLMConfig,
    RoleContext,
    format_candidate_context,
)

logger = logging.getLogger(__name__)


class PitchGenerationError(RuntimeError):
    """Raised when the LLM endpoint fails or is unavailable and fallback is disabled."""


class PitchResult(BaseModel):
    """Result returned by PitchGenerator methods."""

    pitch: str
    model_used: str
    selected_modules: list[str] = []
    fallback_used: bool = False


class RoleFitReport(BaseModel):
    """Deterministic fit analysis of a role against the grounded resume."""

    score: int  # 0-100
    verdict: str  # strong | moderate | weak
    matched_skills: list[str] = []
    missing_skills: list[str] = []
    top_module_ids: list[str] = []
    focus_points: list[str] = []


# Screening question intents answered deterministically from the resume (no LLM, no hallucination)
QUESTION_INTENTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("work_authorization", ("authoriz", "visa", "sponsor", "eligible to work", "work permit", "legally")),
    ("relocation", ("relocat", "bengaluru", "bangalore", "chennai", "coimbatore", "onsite", "on-site", "in office", "hybrid")),
    ("links", ("portfolio", "github", "linkedin", "website", "personal site", "link to")),
    ("compensation", ("salary", "compensation", "ctc", "expected pay", "pay expectation", "lpa")),
    ("notice_period", ("notice period", "start date", "when can you start", "joining date", "available to start")),
)

_NUMERIC_CLAIM_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:%|x\b|k\b|m\b|\+)?", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s)\]]+|\b(?:www\.)?[a-z0-9-]+\.(?:com|io|dev|ai|me|in|app)(?:/[^\s)]*)?", re.IGNORECASE)


BANNED_TERM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("confidential term 'Amazon Nova'", re.compile(r"\bamazon\s+nova\b", re.IGNORECASE)),
    ("confidential term 'Nova'", re.compile(r"\bnova\b", re.IGNORECASE)),
    ("cliche 'thrilled to apply'", re.compile(r"\bthrilled to apply\b", re.IGNORECASE)),
    ("cliche 'excited to apply'", re.compile(r"\bexcited to apply\b", re.IGNORECASE)),
    ("cliche 'fast-paced environment'", re.compile(r"\bfast[- ]paced environment\b", re.IGNORECASE)),
    (
        "cliche 'writing to express my interest'",
        re.compile(r"\bwriting to express (?:my )?interest\b", re.IGNORECASE),
    ),
    ("cliche 'hit the ground running'", re.compile(r"\bhit the ground running\b", re.IGNORECASE)),
)


COVER_NOTE_SYSTEM_PROMPT = """You are drafting a crisp, natural, high-signal direct application note for Wellfound on behalf of Aakash Karthikairaja.

Strict guidelines:
1. Select ONLY the 1 to 2 most relevant items from EXPERIENCE_MODULES matching this role's tech stack and responsibilities. Never list everything on the resume.
2. Greeting: If a hiring contact name is provided, address them naturally (e.g., "Hi <First Name>,"). Otherwise address the company team naturally (e.g., "Hi <Company> team,").
3. Reference one concrete detail from the job description, skills, or company mission so it clearly reads as written specifically for this role.
4. Write 3 to 4 crisp, conversational, direct sentences (cover-letter style, first person). NEVER use clichés ("I am thrilled to apply", "I am excited to apply", "I am writing to express my interest", "fast-paced environment", "hit the ground running").
5. Ground EVERY claim, metric, employer, project, and tool strictly in the provided Resume Profile and EXPERIENCE_MODULES. NEVER mention internal/confidential model names.
6. Use the ROLE FIT ANALYSIS: lead with the strongest matched requirement, and never claim experience with listed "missing" skills (if one matters, frame it honestly as adjacent experience).
7. End with one confident, low-friction closing line (e.g., offering to walk through a relevant project) instead of generic sign-offs.
8. Stay strictly within the character limit. Output ONLY the final message text (no markdown, no preambles)."""


SCREENING_SYSTEM_PROMPT = """You are answering a specific Wellfound job application screening question on behalf of Aakash Karthikairaja.

Strict guidelines:
1. Write a direct, factual 1 to 3 sentence answer tailored to the exact question asked and the role's stack.
2. Ground EVERY claim, metric, link, and tool strictly in the Resume Profile and EXPERIENCE_MODULES. Never fabricate links, posts, employers, or metrics, and never mention confidential internal model names.
3. If the question asks for something outside the resume (e.g., a niche item not listed), stay honest and bridge concisely from the closest real production/ML project in the resume.
4. If asked about logistics (work authorization in India, relocation to Bengaluru/Chennai/Coimbatore, portfolio/GitHub/LinkedIn links), answer directly using the exact resume details.
5. If the question asks about years of experience with a tool, count only what the resume durations support; never inflate.
6. Do not include numbers, metrics, or URLs unless they appear verbatim in the Resume Profile.
7. Stay strictly within the character limit. Output ONLY the answer text."""


class PitchGenerator:
    """Generates tailored cover notes and screening answers via Gemini 3.x, OpenRouter, or Ollama."""

    def __init__(
        self,
        llm_config: LLMConfig | None = None,
        allow_fallback: bool = False,
    ) -> None:
        self.config = (llm_config or LLMConfig()).resolved()
        self.allow_fallback = allow_fallback
        self.candidate_context = format_candidate_context(CANDIDATE_PROFILE)
        self._grounding_corpus = self._build_grounding_corpus()
        self._fit_cache: dict[str, RoleFitReport] = {}
        self._auth_failed: bool = False
        self._client: OpenAI | None = None
        if self.config.api_key:
            self._client = OpenAI(
                base_url=self.config.base_url,
                api_key=self.config.api_key,
                timeout=self.config.timeout_seconds,
                # Disable SDK auto-retries so our explicit 429/503 exponential backoff controls retries
                max_retries=0,
            )

    def _build_completion_kwargs(
        self,
        messages: list[dict[str, str]],
        max_tokens: int,
    ) -> dict[str, Any]:
        """Build OpenAI-compatible chat completion kwargs safely for Gemini 3.x vs other providers."""
        kwargs: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if self.config.provider == "gemini":
            # Gemini 3.x rejects temperature/top_p/top_k with HTTP 400; use reasoning_effort instead
            effort = "minimal" if "lite" in self.config.model.lower() else "low"
            kwargs["reasoning_effort"] = effort
        else:
            kwargs["temperature"] = self.config.temperature
        return kwargs

    @staticmethod
    def _is_retryable_error(exc: Exception) -> bool:
        """Return True on transient HTTP 429 (rate limit) or 503 (service unavailable)."""
        if isinstance(exc, RateLimitError):
            return True
        if isinstance(exc, APIStatusError) and exc.status_code in (429, 503):
            return True
        msg = str(exc).lower()
        return "429" in msg or "503" in msg or "rate limit" in msg or "unavailable" in msg

    def health_check(self, timeout_seconds: float = 12.0) -> tuple[bool, str, float]:
        """Run a lightweight connectivity & latency check against the active LLM endpoint."""
        if self._auth_failed:
            raise PitchGenerationError(
                f"LLM endpoint disabled for this session after auth/billing error ({self.config.provider})."
            )
        if self._client is None:
            return (
                False,
                f"Missing API key for provider '{self.config.provider}'.",
                0.0,
            )

        t0 = time.monotonic()
        try:
            kwargs = self._build_completion_kwargs(
                messages=[{"role": "user", "content": "Reply with OK."}],
                max_tokens=12,
            )
            resp = self._client.with_options(timeout=timeout_seconds).chat.completions.create(
                **kwargs
            )
            elapsed = round(time.monotonic() - t0, 2)
            text = (resp.choices[0].message.content or "").strip()
            return (
                True,
                f"Connected to {self.config.provider}/{self.config.model} ({elapsed}s): {text or 'OK'}",
                elapsed,
            )
        except Exception as exc:
            elapsed = round(time.monotonic() - t0, 2)
            return (
                False,
                f"{self.config.provider}/{self.config.model} failed in {elapsed}s: {exc}",
                elapsed,
            )

    @staticmethod
    def _clean_text(text: str) -> str:
        """Normalize whitespace and strip surrounding quotes if the model added any."""
        cleaned = re.sub(r"\s+", " ", text).strip()
        if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
            cleaned = cleaned[1:-1].strip()
        return cleaned

    @staticmethod
    def find_guardrail_violations(text: str) -> list[str]:
        """Return list of confidential-term or cliché violations found in a draft."""
        violations: list[str] = []
        for label, pattern in BANNED_TERM_PATTERNS:
            if pattern.search(text):
                violations.append(label)
        return violations

    @staticmethod
    def _trim_to_sentence_boundary(text: str, max_chars: int) -> str:
        """Trim text to <= max_chars at a true sentence boundary without mid-sentence cuts."""
        cleaned = PitchGenerator._clean_text(text)
        if len(cleaned) <= max_chars:
            return cleaned

        candidate_ends: list[int] = []
        for match in re.finditer(r"[.!?](?=\s+[A-Z0-9\"']|$)", cleaned):
            end_pos = match.end()
            if end_pos > max_chars:
                continue
            prefix = cleaned[max(0, match.start() - 12) : match.end()]
            if re.search(r"\b(?:e\.g\.|i\.e\.|vs\.|Dr\.|Mr\.|Ms\.|Prof\.)$", prefix, re.IGNORECASE):
                continue
            candidate_ends.append(end_pos)

        if candidate_ends:
            return cleaned[: candidate_ends[-1]].strip()

        slice_limit = max(1, max_chars - 1)
        head = cleaned[:slice_limit].rsplit(" ", 1)[0].rstrip(",;:- ")
        if not head:
            head = cleaned[:slice_limit].rstrip()
        return f"{head}."

    def _build_grounding_corpus(self) -> str:
        parts = [self.candidate_context]
        for mod in EXPERIENCE_MODULES:
            parts.append(" ".join(str(v) for v in mod.values()))
        return " ".join(parts).lower()

    def find_grounding_violations(self, text: str, role_context: RoleContext | None = None) -> list[str]:
        """Flag numeric claims or URLs that do not appear in the resume (or the job post itself)."""
        allowed = self._grounding_corpus
        if role_context is not None:
            allowed += " " + " ".join(
                [role_context.job_description, role_context.company_summary, role_context.role_title]
            ).lower()
        violations: list[str] = []
        for match in _URL_RE.finditer(text):
            url = match.group(0).lower().rstrip(".,;").removeprefix("https://").removeprefix("http://").removeprefix("www.")
            if url and url not in allowed:
                violations.append(f"unverified link '{match.group(0)}'")
        for match in _NUMERIC_CLAIM_RE.finditer(text):
            token = match.group(0).strip().lower()
            digits = re.sub(r"[^0-9.]", "", token)
            if not digits or len(digits) == 1 and not token.endswith(("%", "x", "+")):
                continue  # small bare numbers ("2 projects") are low-risk
            if digits not in allowed:
                violations.append(f"unverified metric '{match.group(0).strip()}'")
        return violations

    def analyze_role_fit(self, role_context: RoleContext) -> RoleFitReport:
        """Score how well the grounded resume matches the role (cached per job URL)."""
        cache_key = role_context.job_url or f"{role_context.company_name}|{role_context.role_title}"
        if cache_key in self._fit_cache:
            return self._fit_cache[cache_key]

        haystack = " ".join(
            [role_context.role_title, " ".join(role_context.skills), role_context.job_description]
        ).lower()
        resume_stack = {t.lower() for t in CANDIDATE_PROFILE.core_stack}
        for mod in EXPERIENCE_MODULES:
            resume_stack.update(t.lower() for t in mod.get("stack", []))
            resume_stack.update(t.replace("_", " ").lower() for t in mod.get("domain_tags", []))

        role_skills = [s.strip() for s in role_context.skills if s.strip()]
        matched: list[str] = []
        missing: list[str] = []
        for skill in role_skills:
            sl = skill.lower()
            if any(sl == r or sl in r or (len(r) > 2 and r in sl) for r in resume_stack):
                matched.append(skill)
            else:
                missing.append(skill)
        # Resume tools mentioned in the JD even if not tagged as skills
        jd_hits = sorted({t for t in resume_stack if len(t) > 2 and re.search(rf"\b{re.escape(t)}\b", haystack)})
        for hit in jd_hits:
            if not any(hit == m.lower() for m in matched):
                matched.append(hit)

        ranked = self._rank_modules(role_context)
        skill_ratio = len([m for m in matched if m in role_skills]) / len(role_skills) if role_skills else 0.5
        breadth = min(len(jd_hits), 10) / 10
        score = int(round(100 * (0.6 * skill_ratio + 0.4 * breadth)))
        verdict = "strong" if score >= 65 else "moderate" if score >= 40 else "weak"

        focus: list[str] = []
        for line in re.split(r"[\n•\-–]|(?<=[.!?])\s", role_context.job_description):
            line = line.strip()
            if 25 <= len(line) <= 200 and any(re.search(rf"\b{re.escape(h)}\b", line.lower()) for h in jd_hits):
                focus.append(line)
            if len(focus) >= 3:
                break

        report = RoleFitReport(
            score=score,
            verdict=verdict,
            matched_skills=matched[:12],
            missing_skills=missing[:8],
            top_module_ids=[m["id"] for m in ranked[:2]],
            focus_points=focus,
        )
        self._fit_cache[cache_key] = report
        return report

    @staticmethod
    def _format_fit_for_prompt(report: RoleFitReport) -> str:
        lines = [
            f"Fit score: {report.score}/100 ({report.verdict})",
            f"Matched requirements: {', '.join(report.matched_skills) or 'none detected'}",
            f"Missing (do NOT claim): {', '.join(report.missing_skills) or 'none'}",
        ]
        if report.focus_points:
            lines.append("JD lines worth referencing: " + " | ".join(report.focus_points))
        return "\n".join(lines)

    @staticmethod
    def detect_role_track(role_context: RoleContext) -> str:
        """Classify role into an adaptive positioning track: forward_deployed, backend, fullstack, or ai_ml."""
        title_skills = " ".join([role_context.role_title, " ".join(role_context.skills)]).lower()
        jd_lower = role_context.job_description[:1200].lower()
        combined = f"{title_skills} {jd_lower}"

        if any(
            k in combined
            for k in (
                "forward deployed",
                "fde",
                "solutions engineer",
                "solution engineer",
                "customer engineer",
                "field engineer",
                "deployment engineer",
                "implementation engineer",
                "technical solutions",
            )
        ):
            return "forward_deployed"
        if any(
            k in title_skills
            for k in ("backend", "back-end", "back end", "api engineer", "platform engineer", "data engineer", "python developer", "devops", "infrastructure")
        ) and not any(k in title_skills for k in ("ai", "ml", "machine learning", "llm", "genai", "data scientist")):
            return "backend"
        if any(
            k in title_skills
            for k in ("full stack", "full-stack", "software engineer", "software developer", "sde", "product engineer", "founding engineer", "member of technical staff")
        ) and not any(k in title_skills for k in ("ai", "ml", "machine learning", "llm", "genai", "data scientist")):
            return "fullstack"
        return "ai_ml"

    @staticmethod
    def classify_question(question_text: str) -> str:
        """Return a deterministic intent for logistics questions, or 'open_ended'."""
        q = question_text.lower()
        for intent, keys in QUESTION_INTENTS:
            if any(k in q for k in keys):
                return intent
        return "open_ended"

    @staticmethod
    def _deterministic_answer(intent: str) -> str | None:
        p = CANDIDATE_PROFILE
        if intent == "work_authorization":
            return (
                "Yes, I am authorized to work in India without sponsorship."
                if p.work_authorized_india
                else "I would require sponsorship to work in India."
            )
        if intent == "relocation":
            return (
                "Yes, I am open to relocating to Bengaluru, Chennai, or Coimbatore, and comfortable with remote or hybrid setups."
                if p.willing_to_relocate
                else "I prefer remote roles but am open to discussing hybrid arrangements."
            )
        if intent == "links":
            return f"Portfolio: {p.portfolio_url} | GitHub: {p.github_url} | LinkedIn: {p.linkedin_url}"
        if intent == "compensation":
            return "I'm flexible and open to a competitive package aligned with the role's scope and market standards; happy to discuss specifics."
        if intent == "notice_period":
            return "I can start promptly and am flexible to align with your team's timeline."
        return None

    @staticmethod
    def _rank_modules(role_context: RoleContext) -> list[dict[str, Any]]:
        """Rank EXPERIENCE_MODULES by keyword overlap with role title, skills, and JD."""
        haystack = " ".join(
            [
                role_context.role_title,
                role_context.company_summary,
                " ".join(role_context.skills),
                role_context.job_description,
            ]
        ).lower()

        scored: list[tuple[int, int, dict[str, Any]]] = []
        for idx, mod in enumerate(EXPERIENCE_MODULES):
            score = 0
            for tag in mod.get("domain_tags", []):
                token = tag.replace("_", " ").lower()
                if token in haystack or tag.lower() in haystack:
                    score += 3
            for tool in mod.get("stack", []):
                if tool.lower() in haystack:
                    score += 2
            scored.append((score, -idx, mod))

        scored.sort(reverse=True)
        return [item[2] for item in scored]

    @staticmethod
    def _format_modules_for_prompt(modules: list[dict[str, Any]]) -> str:
        lines = []
        for mod in modules:
            tags = ", ".join(mod.get("domain_tags", []))
            stack = ", ".join(mod.get("stack", []))
            lines.append(
                f"- [{mod['id']}] {mod['role']} at {mod['organization']} ({mod['duration']})\n"
                f"  Tags: {tags} | Stack: {stack}\n"
                f"  Details: {mod['summary']}"
            )
        return "\n".join(lines)

    @staticmethod
    def detect_role_track(role_context: RoleContext) -> str:
        """Classify role into an adaptive positioning track: forward_deployed, backend, fullstack, or ai_ml."""
        title_skills = " ".join([role_context.role_title, " ".join(role_context.skills)]).lower()
        jd_lower = role_context.job_description[:1200].lower()
        combined = f"{title_skills} {jd_lower}"

        if any(
            k in combined
            for k in (
                "forward deployed",
                "fde",
                "solutions engineer",
                "solution engineer",
                "customer engineer",
                "field engineer",
                "deployment engineer",
                "implementation engineer",
                "technical solutions",
            )
        ):
            return "forward_deployed"
        if any(
            k in title_skills
            for k in ("backend", "back-end", "back end", "api engineer", "platform engineer", "data engineer", "python developer", "devops", "infrastructure")
        ) and not any(k in title_skills for k in ("ai", "ml", "machine learning", "llm", "genai", "data scientist")):
            return "backend"
        if any(
            k in title_skills
            for k in ("full stack", "full-stack", "software engineer", "software developer", "sde", "product engineer", "founding engineer", "member of technical staff")
        ) and not any(k in title_skills for k in ("ai", "ml", "machine learning", "llm", "genai", "data scientist")):
            return "fullstack"
        return "ai_ml"

    def _call_llm(self, system_prompt: str, user_prompt: str) -> str:
        """Invoke the LLM endpoint with exponential backoff (up to 3 retries on 429/503)."""
        if self._auth_failed:
            raise PitchGenerationError(
                f"LLM endpoint disabled for this session after auth/billing error ({self.config.provider})."
            )
        if self._client is None:
            raise PitchGenerationError(
                f"No API key configured for LLM provider '{self.config.provider}'."
            )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        kwargs = self._build_completion_kwargs(messages=messages, max_tokens=self.config.max_tokens)

        max_retries = 3
        for attempt in range(max_retries + 1):
            try:
                response = self._client.chat.completions.create(**kwargs)
                content = (response.choices[0].message.content or "").strip()
                cleaned = self._clean_text(content)
                if not cleaned:
                    raise PitchGenerationError("LLM returned an empty response.")
                return cleaned
            except PitchGenerationError:
                raise
            except Exception as exc:
                status_code = getattr(exc, "status_code", None)
                if status_code in (401, 402, 403) or any(
                    tok in str(exc) for tok in ("401", "402", "403")
                ):
                    self._auth_failed = True
                if attempt < max_retries and self._is_retryable_error(exc):
                    delay = (2**attempt) + random.uniform(0.1, 0.4)
                    logger.warning(
                        "Transient LLM error (%s); retrying in %.1fs (%d/%d)...",
                        exc,
                        delay,
                        attempt + 1,
                        max_retries,
                    )
                    time.sleep(delay)
                    continue
                raise PitchGenerationError(
                    f"LLM request failed ({self.config.provider}/{self.config.model}): {exc}"
                ) from exc

        raise PitchGenerationError("LLM request failed after retries.")

    def _generate_with_guardrail(
        self,
        system_prompt: str,
        user_prompt: str,
        role_context: RoleContext | None = None,
    ) -> str:
        """Generate text and reject/regenerate on confidential terms, clichés, or ungrounded claims."""
        current_prompt = user_prompt
        for attempt in range(3):
            draft = self._call_llm(system_prompt, current_prompt)
            violations = self.find_guardrail_violations(draft)
            if role_context is not None:
                violations += self.find_grounding_violations(draft, role_context)
            if not violations:
                return draft
            logger.warning(
                "Draft rejected by post-generation guardrail (%s); regenerating (%d/2)...",
                ", ".join(violations),
                attempt + 1,
            )
            current_prompt = (
                f"{user_prompt}\n\n"
                f"IMPORTANT CORRECTION: Your previous draft was rejected for containing: "
                f"{', '.join(violations)}. Rewrite cleanly without any banned terms, clichés, or claims not present in the resume."
            )
        raise PitchGenerationError(
            "Generated draft repeatedly violated post-generation confidentiality/cliché/grounding guardrail."
        )

    def _fit_within_chars(self, text: str, max_chars: int) -> str:
        """Ensure output stays within max_chars; try one LLM rewrite before sentence trimming."""
        cleaned = self._clean_text(text)
        if len(cleaned) <= max_chars:
            return cleaned

        if self._client is not None:
            try:
                shortened = self._generate_with_guardrail(
                    "Shorten the message below so it fits strictly under the character limit "
                    "using 2-3 complete, natural sentences without losing concrete facts.",
                    f"Character limit: {max_chars}\n\nOriginal message:\n{cleaned}",
                )
                if len(shortened) <= max_chars:
                    return shortened
                cleaned = shortened
            except PitchGenerationError:
                pass

        return self._trim_to_sentence_boundary(cleaned, max_chars)

    def _fallback_cover_note(self, role_context: RoleContext, max_chars: int) -> PitchResult:
        """Adaptive grounded fallback used when --allow-fallback is active or LLM is unavailable."""
        ranked = self._rank_modules(role_context)
        top_two = ranked[:2]
        selected_ids = [m["id"] for m in top_two]
        track = self.detect_role_track(role_context)

        if role_context.hiring_contact_name:
            first_name = role_context.hiring_contact_name.split()[0]
            greeting = f"Hi {first_name},"
        else:
            greeting = f"Hi {role_context.company_name} team,"

        track_hook = {
            "forward_deployed": "hands-on engineering, customer-facing deployment, and production integrations",
            "backend": "scalable Python APIs, SQL/NoSQL pipelines, and containerized cloud deployments",
            "fullstack": "end-to-end production software, backend APIs, and applied cloud/AI integration",
            "ai_ml": "production AI, LLM evaluation, RAG pipelines, and applied ML systems",
        }.get(track, "production software and AI systems")

        second = top_two[1]
        second_summary = second["summary"]
        if second_summary.lower().startswith("m.tech"):
            second_clause = f"I am also completing my {second_summary}"
        else:
            second_clause = (
                f"Previously with {second['organization']}, I "
                f"{second_summary[0].lower() + second_summary[1:]}"
            )

        body = (
            f"{greeting} Your {role_context.role_title} role at {role_context.company_name} "
            f"stood out because it aligns closely with my background across {track_hook}. "
            f"Most recently as {top_two[0]['role']} at {top_two[0]['organization']}, I "
            f"{top_two[0]['summary'][0].lower() + top_two[0]['summary'][1:]} "
            f"{second_clause}"
        )
        return PitchResult(
            pitch=self._trim_to_sentence_boundary(body, max_chars),
            model_used=f"adaptive-fallback:{track}",
            selected_modules=selected_ids,
            fallback_used=True,
        )

    def _fallback_screening_answer(
        self,
        question_text: str,
        role_context: RoleContext,
        max_chars: int,
    ) -> PitchResult:
        """Grounded screening answer fallback used ONLY when --allow-fallback is enabled."""
        q_lower = question_text.lower()
        if any(k in q_lower for k in ("authoriz", "visa", "eligible", "work in india")):
            answer = "Yes, I am authorized to work in India without sponsorship."
        elif any(k in q_lower for k in ("relocat", "bengaluru", "bangalore", "chennai", "coimbatore", "onsite")):
            answer = (
                "Yes, I am open to relocating to Bengaluru, Chennai, or Coimbatore, "
                "and am also comfortable with remote roles."
            )
        elif any(k in q_lower for k in ("portfolio", "github", "linkedin", "website", "link")):
            answer = (
                f"You can view my projects and code at {CANDIDATE_PROFILE.portfolio_url}, "
                f"{CANDIDATE_PROFILE.github_url}, and {CANDIDATE_PROFILE.linkedin_url}."
            )
        else:
            ranked = self._rank_modules(role_context)
            top = ranked[0]
            answer = (
                f"For {role_context.role_title}, my closest experience is as {top['role']} at "
                f"{top['organization']}: {top['summary']} "
                f"Additional code and benchmarks are available at {CANDIDATE_PROFILE.github_url}."
            )
        return PitchResult(
            pitch=self._trim_to_sentence_boundary(answer, max_chars),
            model_used="fallback-template",
            selected_modules=[],
            fallback_used=True,
        )

    def draft_cover_note(
        self,
        role_context: RoleContext,
        max_chars: int = DEFAULT_NOTE_MAX_CHARS,
    ) -> PitchResult:
        """Draft a tailored 3-4 sentence mini cover letter for the main Wellfound note box."""
        ranked_modules = self._rank_modules(role_context)
        modules_block = self._format_modules_for_prompt(ranked_modules[:4])

        trimmed_jd = re.sub(r"\s+", " ", role_context.job_description).strip()[:2200]
        if not trimmed_jd:
            trimmed_jd = f"Role: {role_context.role_title} at {role_context.company_name}."

        contact_line = (
            f"Hiring Contact Name: {role_context.hiring_contact_name}"
            if role_context.hiring_contact_name
            else f"Hiring Contact Name: None provided (address {role_context.company_name} team)"
        )
        company_summary_line = (
            f"Company Summary: {role_context.company_summary[:400]}"
            if role_context.company_summary
            else "Company Summary: Not separately provided"
        )
        skills_line = (
            f"Role Skills: {', '.join(role_context.skills)}"
            if role_context.skills
            else "Role Skills: See job description"
        )

        fit = self.analyze_role_fit(role_context)
        track = self.detect_role_track(role_context)
        track_angle = {
            "forward_deployed": "Position for Forward Deployed / Solutions: emphasize cross-functional deployment, customer/stakeholder workflows, and measurable end-to-end production impact.",
            "backend": "Position for Backend / API / Cloud: emphasize Python REST/FastAPI/Flask services, SQL/NoSQL data pipelines, AWS/GCP, Docker, and CI/CD automation.",
            "fullstack": "Position for Software / Full-Stack / Product Engineering: emphasize end-to-end systems built from database & APIs through cloud deployment.",
            "ai_ml": "Position for AI / ML Engineering: emphasize RAG, LLM evaluation, LangGraph workflows, hallucination reduction, and M.Tech in AI.",
        }[track]
        user_prompt = (
            f"Target Character Limit: strictly <= {max_chars} characters\n"
            f"Adaptive Role Track: {track} — {track_angle}\n"
            f"Company Name: {role_context.company_name}\n"
            f"{company_summary_line}\n"
            f"Role Title: {role_context.role_title}\n"
            f"{skills_line}\n"
            f"{contact_line}\n\n"
            f"Job Description:\n{trimmed_jd}\n\n"
            f"EXPERIENCE_MODULES (ordered by relevance; pick ONLY 1 to 2 most relevant):\n"
            f"{modules_block}\n\n"
            f"Resume Core Stack: {', '.join(CANDIDATE_PROFILE.core_stack[:18])}\n"
            f"Education: {'; '.join(CANDIDATE_PROFILE.education)}\n\n"
            f"ROLE FIT ANALYSIS:\n{self._format_fit_for_prompt(fit)}\n\n"
            "Write the 3-4 sentence cover note now:"
        )

        try:
            raw = self._generate_with_guardrail(COVER_NOTE_SYSTEM_PROMPT, user_prompt, role_context)
            fitted = self._fit_within_chars(raw, max_chars)
            return PitchResult(
                pitch=fitted,
                model_used=self.config.model,
                selected_modules=[m["id"] for m in ranked_modules[:2]],
                fallback_used=False,
            )
        except PitchGenerationError as exc:
            if not self.allow_fallback:
                raise
            logger.warning("%s — using fallback because --allow-fallback is active.", exc)
            return self._fallback_cover_note(role_context, max_chars)

    def answer_screening_question(
        self,
        question_text: str,
        role_context: RoleContext,
        max_chars: int = DEFAULT_NOTE_MAX_CHARS,
    ) -> PitchResult:
        """Draft a direct, factual 1-3 sentence answer for a custom screening textarea."""
        intent = self.classify_question(question_text)
        direct = self._deterministic_answer(intent)
        if direct is not None:
            return PitchResult(
                pitch=self._trim_to_sentence_boundary(direct, max_chars),
                model_used=f"resume-rule:{intent}",
                selected_modules=[],
                fallback_used=False,
            )

        fit = self.analyze_role_fit(role_context)
        ranked_modules = self._rank_modules(role_context)
        modules_block = self._format_modules_for_prompt(ranked_modules[:4])

        user_prompt = (
            f"Target Character Limit: strictly <= {max_chars} characters\n"
            f"Company: {role_context.company_name}\n"
            f"Role: {role_context.role_title}\n"
            f"Role Skills: {', '.join(role_context.skills)}\n"
            f"Screening Question:\n{question_text}\n\n"
            f"Resume Profile:\n{self.candidate_context}\n\n"
            f"Top Relevant EXPERIENCE_MODULES:\n{modules_block}\n\n"
            f"ROLE FIT ANALYSIS:\n{self._format_fit_for_prompt(fit)}\n\n"
            "Write the direct 1-3 sentence answer now:"
        )

        try:
            raw = self._generate_with_guardrail(SCREENING_SYSTEM_PROMPT, user_prompt, role_context)
            fitted = self._fit_within_chars(raw, max_chars)
            return PitchResult(
                pitch=fitted,
                model_used=self.config.model,
                selected_modules=[],
                fallback_used=False,
            )
        except PitchGenerationError as exc:
            if not self.allow_fallback:
                raise
            logger.warning("%s — using fallback because --allow-fallback is active.", exc)
            return self._fallback_screening_answer(question_text, role_context, max_chars)
