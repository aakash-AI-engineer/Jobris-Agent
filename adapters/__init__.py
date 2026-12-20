"""Portal adapters package for multi-portal Jobris automation."""

from .base import BasePortalAdapter, JobListing
from .linkedin import LinkedInAdapter

__all__ = ["BasePortalAdapter", "JobListing", "LinkedInAdapter"]
