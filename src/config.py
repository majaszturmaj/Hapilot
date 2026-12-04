"""Hapilot settings — the one place that reads the environment (.env) and config/profiles.yaml.

Every tunable value lives here; modules call ``get_settings()`` instead of reading os.environ.
Model endpoints are restricted to local/LAN addresses (see ``is_local_url``).
"""

from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Optional
from urllib.parse import urlparse

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class ConfigError(RuntimeError):
    """Invalid or missing configuration."""


class NotLocalEndpoint(ConfigError):
    """A model endpoint points outside the local machine / LAN."""


# --------------------------------------------------------------------------- endpoints

def is_local_url(url: str) -> bool:
    """True for loopback, private (RFC 1918 / ULA) and *.local / *.localhost hosts."""
    host = (urlparse(url).hostname or "").lower()
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def assert_local_url(url: str) -> None:
    if not is_local_url(url):
        raise NotLocalEndpoint(
            f"Endpoint {url!r} is not a local/LAN address. Hapilot only talks to models on this machine or the local network."
        )


# The v3 agent container reaches its model only through a relay on its internal network, under this host name; the
# relay itself forwards to the local model server (agent/README.md).
AGENT_RELAY_HOST = "model"


# --------------------------------------------------------------------------- profiles

@dataclass(frozen=True)
class ModelSpec:
    """One model as seen by Hapilot: an OpenAI-compatible endpoint plus request parameters."""

    key: str
    base_url: str
    model: str
    api_key: str = "local"
    temperature: float = 0.3
    max_tokens: Optional[int] = 2500
    timeout: float = 600.0
    extra_body: Mapping[str, Any] = field(default_factory=dict)
    seed: Optional[int] = None


@dataclass(frozen=True)
class Profile:
    """Maps agent roles (planner, knowledge, writer, coder, …) to models."""

    name: str
    description: str
    models: Mapping[str, ModelSpec]
    roles: Mapping[str, Mapping[str, Any]]  # role -> {"model": key, overrides...}

    def model_for(self, role: str) -> ModelSpec:
        entry = self.roles.get(role) or self.roles.get("default")
        if entry is None:
            raise ConfigError(f"Profile {self.name!r} has no model for role {role!r} and no 'default' role")
        spec = self.models[entry["model"]]
        overrides = {k: v for k, v in entry.items() if k in ("temperature", "max_tokens", "timeout")}
        if overrides:
            spec = ModelSpec(**{**spec.__dict__, **overrides})
        return spec

    def default_model(self) -> ModelSpec:
        return self.model_for("default")


_ENV_REF = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}")


def _expand(value: Any, env: Mapping[str, str]) -> Any:
    """Expand ${VAR} and ${VAR:-default} in strings, recursively."""
    if isinstance(value, str):
        return _ENV_REF.sub(lambda m: env.get(m.group(1), m.group(2) or ""), value)
    if isinstance(value, dict):
        return {k: _expand(v, env) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v, env) for v in value]
    return value


def load_profiles(path: Path, env: Mapping[str, str]) -> tuple[dict[str, Profile], str]:
    """Parse the profiles file. Returns (profiles, default profile name)."""
    if not path.is_file():
        raise ConfigError(f"Profiles file not found: {path}")
    raw = _expand(yaml.safe_load(path.read_text(encoding="utf-8")) or {}, env)
    endpoint = raw.get("endpoint", "")
    profiles: dict[str, Profile] = {}
    for name, body in (raw.get("profiles") or {}).items():
        models = {}
        for key, m in (body.get("models") or {}).items():
            base_url = m.get("base_url") or endpoint
            if not base_url or not m.get("model"):
                raise ConfigError(f"Profile {name!r}, model {key!r}: 'model' and an endpoint are required")
            assert_local_url(base_url)
            models[key] = ModelSpec(
                key=key,
                base_url=base_url.rstrip("/"),
                model=m["model"],
                api_key=m.get("api_key", "local"),
                temperature=float(m.get("temperature", 0.3)),
                max_tokens=m.get("max_tokens", 2500),
                timeout=float(m.get("timeout", 600)),
                extra_body=m.get("extra_body") or {},
            )
        roles = {}
        for role, entry in (body.get("roles") or {}).items():
            entry = {"model": entry} if isinstance(entry, str) else dict(entry)
            if entry.get("model") not in models:
                raise ConfigError(f"Profile {name!r}, role {role!r}: unknown model {entry.get('model')!r}")
            roles[role] = entry
        if "default" not in roles:
            raise ConfigError(f"Profile {name!r} needs a 'default' role")
        profiles[name] = Profile(name=name, description=body.get("description", ""), models=models, roles=roles)
    if not profiles:
        raise ConfigError(f"No profiles defined in {path}")
    default = raw.get("default") or next(iter(profiles))
    if default not in profiles:
        raise ConfigError(f"Default profile {default!r} is not defined in {path}")
    return profiles, default


# --------------------------------------------------------------------------- settings

@dataclass(frozen=True)
class Settings:
    data_dir: Path
    workspace_root: Path
    state_dir: Path
    docs_dir: Path
    added_docs_dir: Path
    chroma_path: Path
    collection: str
    embedding_model: str
    rag_top_k: int
    profiles: Mapping[str, Profile]
    default_profile: str
    plan_mode: str
    approval_policy: str
    recursion_limit: int
    python_timeout: int
    latex_timeout: int
    sandbox_image: str
    sandbox_memory: str
    sandbox_cpus: float
    sandbox_pids: int
    max_edit_chars: int
    n8n_webhook_base: str
    ui_port: int = 8601
    modelswap_port: int = 8611
    backend_port: int = 8612
    ocr_enabled: bool = True
    ocr_image: str = "hapilot-ocr:0.1"
    ocr_languages: str = "pol+eng"
    ui_host: str = "127.0.0.1"
    ui_ssl_cert: Optional[Path] = None
    ui_ssl_key: Optional[Path] = None
    update_branch: str = "main"
    kb_max_upload_mb: int = 50
    kb_rescan_minutes: float = 5.0
    kb_trash_days: int = 30
    agent_workspace_root: Optional[Path] = None  # v3 agent: per-conversation folders (src/agent_workspace.py)
    # v3 engine in the UI (src/agent_engine.py); "v2" (default) keeps the LangGraph agent
    engine: str = "v2"
    agent_image: str = "hapilot-agent:0.12"
    agent_network: str = "hapilot-v3-izolowana"
    agent_model_url: str = "http://model:8000/v1"  # as the container sees it: the relay on its internal network
    agent_model: str = "qwen3.6-27b-q4km"
    agent_allow: str = "model:8000"
    agent_timeout: int = 900
    # the model server's window (llama-server -c) and reply reserve (-n); 0 = unknown: no limits, no history fitting
    agent_context: int = 65536
    agent_max_output: int = 16000
    agent_email: bool = False
    agent_rules: Optional[Path] = None
    # the relay container (hapilotctl agent up) and where it forwards: the local model server, as the Docker bridge
    # reaches it (agent/README.md, docs/deployment.md)
    agent_relay: str = "hapilot-v3-przekaznik"
    agent_upstream: str = "172.17.0.1:8000"

    def profile(self, name: Optional[str] = None) -> Profile:
        name = name or self.default_profile
        if name not in self.profiles:
            raise ConfigError(f"Unknown profile {name!r}; defined: {', '.join(self.profiles)}")
        return self.profiles[name]


def load_settings(env: Optional[Mapping[str, str]] = None) -> Settings:
    """Build Settings from an environment mapping (defaults to os.environ after loading .env)."""
    if env is None:
        if os.environ.get("HAPILOT_SKIP_DOTENV") != "1":  # unit tests set it: the host's .env must not reach them
            load_dotenv(PROJECT_ROOT / ".env")
        env = os.environ

    def get(name: str, default: str) -> str:
        return env.get(name, default)

    def path(name: str, default: Path) -> Path:
        p = Path(get(name, str(default))).expanduser()
        return p if p.is_absolute() else (PROJECT_ROOT / p)

    def port(name: str, default: int) -> int:
        try:
            value = int(get(name, str(default)))
        except ValueError:
            raise ConfigError(f"{name} must be a port number") from None
        if not 1024 <= value <= 65535:
            raise ConfigError(f"{name}={value}: use a port between 1024 and 65535")
        return value

    data_dir = path("HAPILOT_DATA_DIR", PROJECT_ROOT / "var")
    profiles, default_profile = load_profiles(path("HAPILOT_PROFILES_FILE", PROJECT_ROOT / "config" / "profiles.yaml"), env)
    default_profile = get("HAPILOT_PROFILE", default_profile)
    if default_profile not in profiles:
        raise ConfigError(f"HAPILOT_PROFILE={default_profile!r} is not defined; defined: {', '.join(profiles)}")

    plan_mode = get("HAPILOT_PLAN_MODE", "auto")
    if plan_mode not in ("auto", "explicit", "off"):
        raise ConfigError("HAPILOT_PLAN_MODE must be auto, explicit or off")
    approval = get("HAPILOT_APPROVAL_POLICY", "ask")
    if approval not in ("ask", "auto"):
        raise ConfigError("HAPILOT_APPROVAL_POLICY must be ask or auto")
    n8n_base = get("HAPILOT_N8N_WEBHOOK_BASE", "http://127.0.0.1:8678/webhook").rstrip("/")
    assert_local_url(n8n_base)  # used only when the optional n8n_operations extension is enabled

    ocr = get("HAPILOT_OCR", "on").strip().lower()
    if ocr not in ("on", "off"):
        raise ConfigError("HAPILOT_OCR must be on or off")
    ocr_languages = get("HAPILOT_OCR_LANGUAGES", "pol+eng").strip()
    if not re.fullmatch(r"[a-z_]+(\+[a-z_]+)*", ocr_languages):  # Tesseract language codes, e.g. pol+eng
        raise ConfigError("HAPILOT_OCR_LANGUAGES must be Tesseract language codes joined by '+', e.g. pol+eng")

    ui_host = get("HAPILOT_UI_HOST", "127.0.0.1").strip()
    try:
        ipaddress.ip_address(ui_host)
    except ValueError:
        raise ConfigError("HAPILOT_UI_HOST must be an IP address of this machine: 127.0.0.1 (default), "
                          "its LAN address or 0.0.0.0 (all interfaces)") from None
    cert, key = get("HAPILOT_UI_SSL_CERT", "").strip(), get("HAPILOT_UI_SSL_KEY", "").strip()
    if bool(cert) != bool(key):
        raise ConfigError("HAPILOT_UI_SSL_CERT and HAPILOT_UI_SSL_KEY must be set together (HTTPS) or both left empty")

    def number(name: str, default: str, low: float, high: float) -> float:
        try:
            value = float(get(name, default))
        except ValueError:
            raise ConfigError(f"{name} must be a number") from None
        if not low <= value <= high:
            raise ConfigError(f"{name}={value:g}: use a value between {low:g} and {high:g}")
        return value

    engine = get("HAPILOT_ENGINE", "v2").strip().lower()
    if engine not in ("v2", "v3"):
        raise ConfigError("HAPILOT_ENGINE must be v2 (LangGraph agent) or v3 (agent container)")
    agent_url = get("HAPILOT_AGENT_MODEL_URL", "http://model:8000/v1").strip()
    upstream = get("HAPILOT_AGENT_UPSTREAM", "172.17.0.1:8000").strip()
    assert_local_url(f"http://{upstream}/")
    if (urlparse(agent_url).hostname or "") != AGENT_RELAY_HOST:
        assert_local_url(agent_url)
    agent_context = int(number("HAPILOT_AGENT_CONTEXT", "65536", 0, 10_000_000))
    if 0 < agent_context < 4096:
        raise ConfigError("HAPILOT_AGENT_CONTEXT: the model's window in tokens (llama-server -c), at least 4096; "
                          "0 = unknown")
    agent_max_output = int(number("HAPILOT_AGENT_MAX_OUTPUT", "16000", 0, 1_000_000))
    if agent_context and agent_max_output >= agent_context:
        raise ConfigError("HAPILOT_AGENT_MAX_OUTPUT must be smaller than HAPILOT_AGENT_CONTEXT")

    def flag(name: str, default: str) -> bool:
        value = get(name, default).strip().lower()
        if value not in ("on", "off"):
            raise ConfigError(f"{name} must be on or off")
        return value == "on"

    return Settings(
        data_dir=data_dir,
        workspace_root=path("HAPILOT_WORKSPACE_DIR", data_dir / "workspace"),
        state_dir=path("HAPILOT_STATE_DIR", data_dir / "task_states"),
        docs_dir=path("HAPILOT_DOCS_DIR", PROJECT_ROOT / "examples" / "demo_company" / "docs"),
        added_docs_dir=path("HAPILOT_ADDED_DOCS_DIR", data_dir / "added_docs"),
        chroma_path=path("HAPILOT_CHROMA_DIR", data_dir / "chroma"),
        collection=get("HAPILOT_COLLECTION", "company_knowledge"),
        embedding_model=get("HAPILOT_EMBEDDING_MODEL", "intfloat/multilingual-e5-base"),
        rag_top_k=int(get("HAPILOT_RAG_TOP_K", "8")),
        profiles=profiles,
        default_profile=default_profile,
        plan_mode=plan_mode,
        approval_policy=approval,
        recursion_limit=int(get("HAPILOT_RECURSION_LIMIT", "50")),
        python_timeout=int(get("HAPILOT_PYTHON_TIMEOUT", "60")),
        latex_timeout=int(get("HAPILOT_LATEX_TIMEOUT", "120")),
        sandbox_image=get("HAPILOT_SANDBOX_IMAGE", "hapilot-sandbox:0.2"),
        sandbox_memory=get("HAPILOT_SANDBOX_MEMORY", "1g"),
        sandbox_cpus=float(get("HAPILOT_SANDBOX_CPUS", "1.0")),
        sandbox_pids=int(get("HAPILOT_SANDBOX_PIDS", "128")),
        max_edit_chars=int(get("HAPILOT_MAX_EDIT_CHARS", "20000")),
        n8n_webhook_base=n8n_base,
        ui_port=port("HAPILOT_UI_PORT", 8601),
        modelswap_port=port("HAPILOT_MODELSWAP_PORT", 8611),
        backend_port=port("HAPILOT_BACKEND_PORT", 8612),
        ocr_enabled=ocr == "on",
        ocr_image=get("HAPILOT_OCR_IMAGE", "hapilot-ocr:0.1"),
        ocr_languages=ocr_languages,
        ui_host=ui_host,
        ui_ssl_cert=path("HAPILOT_UI_SSL_CERT", Path()) if cert else None,
        ui_ssl_key=path("HAPILOT_UI_SSL_KEY", Path()) if key else None,
        update_branch=get("HAPILOT_UPDATE_BRANCH", "main").strip() or "main",
        kb_max_upload_mb=int(number("HAPILOT_KB_MAX_UPLOAD_MB", "50", 1, 1024)),
        kb_rescan_minutes=number("HAPILOT_KB_RESCAN_MINUTES", "5", 0, 1440),  # 0: no periodic re-check
        kb_trash_days=int(number("HAPILOT_KB_TRASH_DAYS", "30", 1, 3650)),
        agent_workspace_root=path("HAPILOT_AGENT_WORKSPACE_DIR", data_dir / "agent_workspace"),
        engine=engine,
        agent_image=get("HAPILOT_AGENT_IMAGE", "hapilot-agent:0.12").strip(),
        agent_network=get("HAPILOT_AGENT_NETWORK", "hapilot-v3-izolowana").strip(),
        agent_model_url=agent_url,
        agent_model=get("HAPILOT_AGENT_MODEL", "qwen3.6-27b-q4km").strip(),
        agent_allow=get("HAPILOT_AGENT_ALLOW", "model:8000").strip(),
        agent_timeout=int(number("HAPILOT_AGENT_TIMEOUT", "900", 60, 7200)),
        agent_context=agent_context,
        agent_max_output=agent_max_output,
        agent_email=flag("HAPILOT_AGENT_EMAIL", "off"),
        agent_rules=path("HAPILOT_AGENT_RULES", PROJECT_ROOT / "agent" / "rules" / "hapilot.md"),
        agent_relay=get("HAPILOT_AGENT_RELAY", "hapilot-v3-przekaznik").strip(),
        agent_upstream=upstream,
    )


def load_agent_profiles(path: Optional[Path] = None) -> tuple[dict[str, dict], str]:
    """The v3 agent's model profiles (config/agent_profiles.yaml, or HAPILOT_AGENT_PROFILES_FILE): ({name: {"model",
    "description"}}, default name)."""
    if path is None:
        raw_path = os.environ.get("HAPILOT_AGENT_PROFILES_FILE")
        path = Path(raw_path).expanduser() if raw_path else PROJECT_ROOT / "config" / "agent_profiles.yaml"
    if not path.is_file():
        raise ConfigError(f"Agent profiles file not found: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    profiles = {}
    for name, body in (raw.get("profiles") or {}).items():
        if not isinstance(body, dict) or not str(body.get("model") or "").strip():
            raise ConfigError(f"Agent profile {name!r}: 'model' is required")
        profiles[str(name)] = {"model": str(body["model"]).strip(), "description": str(body.get("description") or "")}
    default = str(raw.get("default") or next(iter(profiles), ""))
    if default not in profiles:
        raise ConfigError(f"Agent profiles: default {default!r} is not defined")
    return profiles, default


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()


def reset_settings() -> None:
    """Forget cached settings (tests, or after changing the environment)."""
    get_settings.cache_clear()
