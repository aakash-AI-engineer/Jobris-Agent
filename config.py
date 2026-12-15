"""Configuration, resume-grounded candidate profile, experience modules, and runtime settings."""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field


class ExperienceEntry(BaseModel):
    """Structured work experience entry."""

    role: str
    company: str
    duration: str
    location: str = ""
    highlights: list[str]


class TextareaField(BaseModel):
    """Metadata for a visible, enabled textarea detected in a Wellfound modal."""

    index: int
    field_kind: Literal["cover_note", "screening"] = "screening"
    label: str = ""
    placeholder: str = ""
    name: str = ""
    maxlength: int | None = None
    required: bool = False

    def effective_max_chars(self, default_max: int = 750) -> int:
        """Return the smaller of HTML maxlength (if set) and default_max."""
        if self.maxlength is not None and self.maxlength > 0:
            return min(self.maxlength, default_max)
        return default_max

    def prompt_summary(self) -> str:
        """Return the best human-readable prompt text for this textarea."""
        return self.label or self.placeholder or self.name or f"Question {self.index + 1}"


class RoleContext(BaseModel):
    """Full scraped context for an individual Wellfound role modal or job page."""

    job_url: str
    company_name: str
    company_summary: str = ""
    role_title: str
    location_info: str = ""
    skills: list[str] = Field(default_factory=list)
    hiring_contact_name: str | None = None
    job_description: str = ""
    textareas: list[TextareaField] = Field(default_factory=list)


class CandidateProfile(BaseModel):
    """Grounded candidate profile matching the attached PDF resume."""

    name: str
    email: str
    phone: str
    portfolio_url: str
    linkedin_url: str
    github_url: str
    summary: str
    education: list[str]
    experience: list[ExperienceEntry]
    experience_modules: list[dict[str, Any]]
    core_stack: list[str]
    target_roles: list[str]
    preferred_locations: list[str]
    work_authorized_india: bool = True
    willing_to_relocate: bool = True


BASE_DIR: Path = Path(__file__).resolve().parent
ENV_PATH: Path = BASE_DIR / ".env"


def load_env_file(env_path: Path = ENV_PATH) -> None:
    """Load key=value pairs from .env into os.environ without overwriting existing vars."""
    if not env_path.exists():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
    except Exception:
        pass


load_env_file()


def _detect_ollama_model(base_url: str, fallback: str = "qwen2.5:3b") -> str:
    """Return an installed local Ollama model if reachable, preferring fallback if present."""
    parts = urlsplit(base_url)
    tags_url = f"{parts.scheme}://{parts.netloc}/api/tags"
    try:
        with urllib.request.urlopen(tags_url, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
        if fallback in models:
            return fallback
        if models:
            return models[0]
    except Exception:
        pass
    return fallback


GEMINI_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
)


class LLMConfig(BaseModel):
    """OpenAI-compatible LLM configuration (Gemini 3.x/4.x, OpenRouter, or local Ollama)."""

    provider: Literal["gemini", "openrouter", "ollama"] = Field(
        default_factory=lambda: (
            os.getenv("LLM_PROVIDER", "").lower()
            if os.getenv("LLM_PROVIDER", "").lower() in ("gemini", "openrouter", "ollama")
            else (
                "gemini"
                if (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
                else ("openrouter" if os.getenv("OPENROUTER_API_KEY") else "ollama")
            )
        )
    )
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    temperature: float = 0.35
    max_tokens: int = 350
    timeout_seconds: float = 45.0

    def resolved(self) -> "LLMConfig":
        """Resolve defaults based on the selected provider."""
        provider = self.provider
        env_model = os.getenv("LLM_MODEL", "")
        if provider == "gemini":
            base_url = self.base_url or os.getenv(
                "LLM_BASE_URL",
                "https://generativelanguage.googleapis.com/v1beta/openai/",
            )
            api_key = self.api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY", "")
            valid_env = env_model if (env_model.startswith("gemini-") and not env_model.startswith("gemini-2.")) else ""
            model = self.model or valid_env or "gemini-3.5-flash-lite"
        elif provider == "openrouter":
            base_url = self.base_url or os.getenv(
                "LLM_BASE_URL", "https://openrouter.ai/api/v1"
            )
            api_key = self.api_key or os.getenv("OPENROUTER_API_KEY", "")
            valid_env = env_model if "/" in env_model else ""
            model = self.model or valid_env or "anthropic/claude-3.5-haiku"
        else:
            # Default to local Ollama server, auto-selecting an installed model
            base_url = self.base_url or os.getenv(
                "LLM_BASE_URL", "http://localhost:11434/v1"
            )
            api_key = self.api_key or os.getenv("OLLAMA_API_KEY", "ollama")
            valid_env = env_model if (env_model and not env_model.startswith("gemini-") and "/" not in env_model) else ""
            model = self.model or valid_env or _detect_ollama_model(base_url, "qwen2.5:3b")

        return self.model_copy(
            update={"base_url": base_url, "api_key": api_key, "model": model}
        )


# ---------------------------------------------------------------------------
# Tagged Experience Modules (strictly grounded in attached PDF resume)
# ---------------------------------------------------------------------------
EXPERIENCE_MODULES: list[dict[str, Any]] = [
    {
        "id": "amazon_agi_rag_eval",
        "organization": "Amazon AGI",
        "role": "Machine Learning Data Associate - II",
        "duration": "Mar–Nov 2025",
        "domain_tags": [
            "rag",
            "llm",
            "langgraph",
            "langchain",
            "evaluation",
            "hallucination",
            "ci_cd",
            "docker",
            "vector_db",
            "python",
            "backend",
            "data_engineering",
            "deployment",
            "etl",
        ],
        "summary": (
            "Engineered RAG pipelines and parent-child chunking strategies (40% retrieval latency "
            "reduction), built multi-million-token LLM evaluation and LangGraph workflows (35% "
            "faster evaluation, 22% fewer hallucinations via output integrity checks), and automated "
            "CI/CD data ingestion with GitLab CI and Docker."
        ),
        "stack": [
            "Python",
            "RAG",
            "LangGraph",
            "LangChain",
            "Vector DBs",
            "GitLab CI",
            "Docker",
        ],
    },
    {
        "id": "brainvoice_ai_backend",
        "organization": "Brainvoice.ai",
        "role": "Full-Time Developer",
        "duration": "Oct 2023 – Jan 2025",
        "domain_tags": [
            "nlp",
            "conversational_ai",
            "backend",
            "fastapi",
            "hallucination",
            "cost_reduction",
            "tableau",
            "powerbi",
            "sql",
            "cloud",
            "aws",
            "python",
            "forward_deployed",
            "solutions",
            "deployment",
            "client_facing",
            "analytics",
            "product",
            "api",
        ],
        "summary": (
            "Collaborated with senior developers on production AI and conversational intelligence "
            "workflows, reduced model hallucinations, cut lead generation costs by 96%, lowered "
            "compute/operational overhead by 30%, and built Tableau and Power BI analytics dashboards."
        ),
        "stack": ["Python", "SQL", "Tableau", "Power BI", "AWS", "GCP", "REST APIs"],
    },
    {
        "id": "first500days_healthcare_agent",
        "organization": "First500Days (Project)",
        "role": "Healthcare Agentic AI Builder",
        "duration": "Project",
        "domain_tags": [
            "agents",
            "agentic",
            "rag",
            "chatbot",
            "guardrails",
            "healthcare",
            "vector_db",
            "mcp",
        ],
        "summary": (
            "Built a multi-turn Healthcare Agentic AI RAG chatbot grounded in indexed clinical "
            "guidelines with semantic vector retrieval, data-privacy guardrails, and output-validation "
            "pipelines to limit hallucinations."
        ),
        "stack": ["RAG", "Vector DB", "Guardrails", "Agentic Workflows", "Python"],
    },
    {
        "id": "dream_reflection_ai_saas",
        "organization": "Dream Reflection Media (Project)",
        "role": "AI-SaaS Platform Developer",
        "duration": "Project",
        "domain_tags": [
            "fastapi",
            "saas",
            "inference_api",
            "cloud",
            "ci_cd",
            "docker",
            "backend",
            "microservices",
            "python",
            "rest_api",
            "deployment",
            "software_engineering",
        ],
        "summary": (
            "Built a cloud-based AI SaaS platform serving custom ML models via low-latency inference "
            "APIs, optimized backend pipelines for concurrent requests, and configured containerized CI/CD."
        ),
        "stack": ["Python", "FastAPI", "Docker", "CI/CD", "Cloud Inference APIs"],
    },
    {
        "id": "freight_marketplace_founder",
        "organization": "Freight Load-Matching Platform",
        "role": "Founder / Builder",
        "duration": "Project",
        "domain_tags": [
            "founder",
            "full_stack",
            "postgresql",
            "rest_apis",
            "geolocation",
            "logistics",
            "backend",
            "product",
        ],
        "summary": (
            "Designed and built a broker-free logistics marketplace in India (Python, REST APIs, "
            "PostgreSQL, geolocation) connecting shippers with truck operators via load listings, "
            "nearby-load discovery, bidding flow, and GPS tracking."
        ),
        "stack": ["Python", "REST APIs", "PostgreSQL", "Geolocation"],
    },
    {
        "id": "nit_trichy_lstm_xgboost",
        "organization": "NIT Tiruchirappalli (AGNI-S 2026)",
        "role": "Published ML Researcher",
        "duration": "04/2026",
        "domain_tags": [
            "lstm",
            "xgboost",
            "pytorch",
            "time_series",
            "forecasting",
            "shap",
            "flask",
            "research",
            "data_science",
        ],
        "summary": (
            "Authored and presented a Hybrid LSTM-XGBoost decision-level fusion model at AGNI-S 2026 "
            "(NIT Tiruchirappalli) achieving an 18% reduction in prediction error over standalone "
            "baselines with SHAP interpretability, deployed via an end-to-end Flask + SQLite web app."
        ),
        "stack": ["PyTorch", "LSTM", "XGBoost", "SHAP", "Flask", "SQLite"],
    },
    {
        "id": "srm_mtech_ai",
        "organization": "SRM Institute of Science and Technology",
        "role": "M.Tech in Artificial Intelligence",
        "duration": "Aug 2023 – May 2026",
        "domain_tags": [
            "education",
            "pytorch",
            "deep_learning",
            "transformers",
            "lora",
            "peft",
            "ragas",
            "deepeval",
        ],
        "summary": (
            "M.Tech in Artificial Intelligence (Aug 2023 – May 2026, SRM IST), building across "
            "PyTorch, TensorFlow, Transformer architectures, LoRA/PEFT fine-tuning, MCP agentic "
            "workflows, Ragas/DeepEval evaluation, and Pinecone/Milvus/pgvector retrieval."
        ),
        "stack": [
            "PyTorch",
            "TensorFlow",
            "Transformers",
            "LoRA/PEFT",
            "Ragas",
            "DeepEval",
            "Pinecone",
            "Milvus",
            "pgvector",
        ],
    },
]


# ---------------------------------------------------------------------------
# Embedded Candidate Profile (strictly from attached resume)
# ---------------------------------------------------------------------------
CANDIDATE_PROFILE = CandidateProfile(
    name="Aakash Karthikairaja",
    email="aakashkarthi66@gmail.com",
    phone="+919597604885",
    portfolio_url="https://aakash-aiportfolio.netlify.app",
    linkedin_url="https://www.linkedin.com/in/aakashkarthikairaja06",
    github_url="https://github.com/aakash-AI-engineer",
    summary=(
        "AI/ML engineer with 2 years across LLM evaluation, RAG pipelines, and analytics. "
        "Hands-on with multi-million-token LLM evaluation, parent-child chunking, LangGraph "
        "workflows, hallucination reduction, and production RAG systems built on LangChain and "
        "vector databases. M.Tech in Artificial Intelligence (SRM IST, Aug 2023 – May 2026); "
        "conference-published applied ML research."
    ),
    education=[
        "M.Tech in Artificial Intelligence, SRM Institute of Science and Technology (Aug 2023 – May 2026)",
        "B.E. in Mechanical Engineering, Sri Krishna College of Technology",
    ],
    experience=[
        ExperienceEntry(
            role="Machine Learning Data Associate - II",
            company="Amazon AGI",
            duration="Mar–Nov 2025",
            location="Chennai",
            highlights=[
                "Engineered RAG pipelines and parent-child chunking strategies cutting document retrieval latency by 40%",
                "Built multi-million-token LLM evaluation and LangGraph workflows accelerating evaluation by 35%",
                "Implemented programmatic output integrity checks reducing hallucinations by 22%",
                "Automated CI/CD data ingestion workflows with GitLab CI and Docker, shortening retraining cycles by 2+ weeks",
            ],
        ),
        ExperienceEntry(
            role="Full-Time Developer",
            company="Brainvoice.ai",
            duration="Oct 2023 – Jan 2025",
            location="Chennai",
            highlights=[
                "Collaborated with senior developers to build production AI workflows and conversational intelligence systems",
                "Reduced model hallucinations and cut lead generation costs by 96%",
                "Streamlined cloud operational processes, cutting overall overhead and compute costs by 30%",
                "Developed Tableau and Power BI analytics dashboards alongside SQL backend pipelines",
            ],
        ),
    ],
    experience_modules=EXPERIENCE_MODULES,
    core_stack=[
        "Python",
        "PyTorch",
        "TensorFlow",
        "Scikit-Learn",
        "XGBoost",
        "RAG",
        "LangChain",
        "LlamaIndex",
        "MCP",
        "LoRA/PEFT",
        "Ragas",
        "DeepEval",
        "Pinecone",
        "Milvus",
        "pgvector",
        "FastAPI",
        "Flask",
        "REST APIs",
        "PostgreSQL",
        "MongoDB",
        "SQLite",
        "SQL",
        "AWS (S3, EC2, Lambda)",
        "GCP",
        "Docker",
        "GitLab CI",
        "GitHub Actions",
        "MLflow",
    ],
    target_roles=[
        "AI/ML Engineer",
        "Forward Deployed Engineer",
        "Backend Engineer (Python / Cloud)",
        "Software Engineer",
        "Generative AI / RAG Engineer",
        "Solutions / Product Engineer",
        "Data Scientist",
    ],
    preferred_locations=["Bengaluru", "Chennai", "Coimbatore", "Remote", "India"],
    work_authorized_india=True,
    willing_to_relocate=True,
)


# ---------------------------------------------------------------------------
# Search, Filtering, and Agent Runtime Settings
# ---------------------------------------------------------------------------
TARGET_ROLE_KEYWORDS: list[str] = [
    # AI / ML / Data
    "ai",
    "ml",
    "machine learning",
    "generative ai",
    "genai",
    "agentic",
    "llm",
    "rag",
    "langchain",
    "langgraph",
    "openai",
    "data scientist",
    "data engineer",
    "applied ai",
    "nlp",
    "deep learning",
    "pytorch",
    "mlops",
    "computer vision",
    "evaluation",
    "analytics",
    # Backend / Cloud / Software Engineering
    "backend",
    "back-end",
    "back end",
    "python",
    "fastapi",
    "flask",
    "django",
    "api",
    "microservices",
    "distributed systems",
    "sql",
    "postgresql",
    "postgres",
    "nosql",
    "aws",
    "gcp",
    "cloud",
    "docker",
    "ci/cd",
    "software engineer",
    "software developer",
    "sde",
    "full stack",
    "full-stack",
    # Forward Deployed / Solutions / Founding / Product Engineering
    "forward deployed",
    "fde",
    "solutions engineer",
    "solution engineer",
    "customer engineer",
    "field engineer",
    "deployment engineer",
    "applied engineer",
    "product engineer",
    "founding engineer",
    "implementation engineer",
    "member of technical staff",
    "automation",
]

LOCATION_PREFERENCES: list[str] = [
    "bengaluru",
    "bangalore",
    "chennai",
    "coimbatore",
    "remote",
    "india",
]

# Adaptive Wellfound discovery across AI/ML, Backend, Software, Forward Deployed / Solutions, and Data roles
WELLFOUND_SEARCH_URLS: list[str] = [
    "https://wellfound.com/jobs",
    "https://wellfound.com/role/l/artificial-intelligence-engineer/india",
    "https://wellfound.com/role/l/machine-learning-engineer/india",
    "https://wellfound.com/role/l/backend-engineer/india",
    "https://wellfound.com/role/l/software-engineer/india",
    "https://wellfound.com/role/l/solutions-engineer/india",
    "https://wellfound.com/role/l/full-stack-engineer/india",
    "https://wellfound.com/role/l/data-scientist/india",
    "https://wellfound.com/role/l/python-developer/india",
]

# External ATS domains that trigger manual_review logging instead of auto-apply
EXTERNAL_ATS_DOMAINS: tuple[str, ...] = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "workday.com",
    "myworkdayjobs.com",
    "smartrecruiters.com",
    "bamboohr.com",
    "icims.com",
    "jobvite.com",
    "applytojob.com",
    "rippling.com",
    "keka.com",
    "zohorecruit.com",
    "recruitee.com",
    "breezy.hr",
    "workable.com",
    "taleo.net",
    "successfactors.com",
)

DAILY_APPLICATION_CAP: int = 50
MAX_APPLICATIONS_PER_COMPANY: int = 2
MAX_EXPERIENCE_YEARS: int = 3
DEFAULT_NOTE_MAX_CHARS: int = 750
DELAY_MIN_SECONDS: float = 2.5
DELAY_MAX_SECONDS: float = 5.5

PLAYWRIGHT_PROFILE_DIR: Path = BASE_DIR / "playwright_profile"
DB_PATH: Path = BASE_DIR / "applications.db"

USER_AGENT: str = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
VIEWPORT: dict[str, int] = {"width": 1366, "height": 840}


def format_candidate_context(profile: CandidateProfile = CANDIDATE_PROFILE) -> str:
    """Render the candidate profile into a compact, grounded text block for LLM prompts."""
    exp_lines = []
    for item in profile.experience:
        bullets = "; ".join(item.highlights)
        exp_lines.append(f"- {item.role} at {item.company} ({item.duration}): {bullets}")

    return (
        f"Name: {profile.name}\n"
        f"Summary: {profile.summary}\n"
        f"Education: {'; '.join(profile.education)}\n"
        f"Experience:\n" + "\n".join(exp_lines) + "\n"
        f"Core Stack: {', '.join(profile.core_stack)}\n"
        f"Links: Portfolio={profile.portfolio_url} | GitHub={profile.github_url} | LinkedIn={profile.linkedin_url}\n"
        f"Work Authorized in India: {'Yes' if profile.work_authorized_india else 'No'} | "
        f"Willing to Relocate (Bengaluru/Chennai/Coimbatore): {'Yes' if profile.willing_to_relocate else 'No'}"
    )
