"""Base portal adapter types and interface for multi-portal job automation."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field


class JobListing(BaseModel):
    """Normalized job listing discovered from any supported job portal."""

    portal: str
    external_job_id: str = ""
    url: str
    apply_url: str = ""
    title: str
    company: str
    location: str = ""
    is_easy_apply: bool = False
    description: str = ""
    skills: list[str] = Field(default_factory=list)
    screening_questions: list[str] = Field(default_factory=list)


class BasePortalAdapter(ABC):
    """Abstract contract implemented by every Jobris portal adapter."""

    portal_name: str = "base"

    @abstractmethod
    def search_jobs(
        self,
        page: Any,
        query: str,
        location: str,
        limit: int = 25,
    ) -> list[JobListing]:
        """Collect normalized JobListing items from a portal search page."""

    @abstractmethod
    def extract_job_details(self, page: Any, job: JobListing) -> JobListing:
        """Enrich a JobListing with full JD, Easy Apply / external ATS status, and prompts."""

    @abstractmethod
    def prepare_application(
        self,
        page: Any,
        job: JobListing,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Deduplicate, draft pitch/answers, prefill portal fields, and return step outcome."""
