"""Configuration loader and strict schema validator for manualgen."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml


VALID_ENVIRONMENTS = {"staging", "demo", "produksi"}
VALID_ACTIONS = {
    "goto",
    "click",
    "fill",
    "select",
    "check",
    "uncheck",
    "press",
    "hover",
    "wait_for",
    "wait",
    "scroll_to",
    "open_confirm",
    "setup",
    "note_only",
}
VALID_LLM_PROVIDERS = {"gemini", "openai", "anthropic"}
VALID_SCOPE_MODES = {"all", "selected"}

DEFAULT_RISKY_KEYWORDS = [
    "hapus",
    "delete",
    "remove",
    "bayar",
    "pay",
    "checkout",
    "kirim",
    "send",
    "submit order",
    "konfirmasi pembayaran",
    "reset",
    "logout",
    "keluar",
    "nonaktifkan",
    "ekspor",
    "export",
    "publish",
    "approve",
]

MAX_STEPS_PER_MODULE = 40
MAX_TITLE_LEN = 120
MAX_DESC_LEN = 600
MAX_SELECTOR_LEN = 300

_ALLOWED_MODULE_KEYS = {
    "id",
    "title",
    "intro",
    "target_role",
    "prerequisites",
    "workflows",
    "setup",
    "teardown",
}
_ALLOWED_WORKFLOW_KEYS = {"name", "goal", "prerequisites", "steps"}
_ALLOWED_STEP_KEYS = {
    "action",
    "title",
    "description",
    "selector",
    "value",
    "fields",
    "note",
    "note_type",
    "screenshot",
    "highlight",
    "risky_stop",
    "allow_risky",
    "reviewed",
}
_ALLOWED_FIELD_KEYS = {"selector", "value", "label"}


def load_dotenv(dotenv_path: Path | None = None) -> None:
    """Load key=value pairs from .env without overriding existing os.environ."""
    candidates = [dotenv_path] if dotenv_path else [Path(".env")]
    for path in candidates:
        if not path or not path.exists():
            continue
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if val.startswith('"') and '"' in val[1:]:
                val = val[1 : val.index('"', 1)]
            elif val.startswith("'") and "'" in val[1:]:
                val = val[1 : val.index("'", 1)]
            else:
                val = re.split(r"\s+#", val, maxsplit=1)[0].strip()
            if key and key not in os.environ:
                os.environ[key] = val


@dataclass
class LLMConfig:
    provider: str = "openai"  # openai (juga DeepSeek/Ollama/OpenRouter) | anthropic | gemini
    model: str = "gpt-4o-mini"
    api_key_env: str = "LLM_API_KEY"
    base_url: str = ""
    temperature: float = 0.2
    max_calls: int = 50
    timeout_seconds: int = 60

    def resolve_api_key(self) -> str:
        """Read LLM API key from environment variable without storing it on disk."""
        value = os.environ.get(self.api_key_env, "") if self.api_key_env else ""
        if not value:
            is_local = any(
                host in self.base_url for host in ("localhost", "127.0.0.1", "0.0.0.0")
            )
            if is_local:
                return ""
            raise RuntimeError(
                f"Environment variable '{self.api_key_env}' belum di-set atau kosong."
            )
        return value


@dataclass
class AuthConfig:
    username: str = ""
    password_env: str = ""
    login_url: str = ""
    username_selector: str = (
        "input[name='username'], input[name='email'], input[type='email'], input[type='text']"
    )
    password_selector: str = "input[name='password'], input[type='password']"
    submit_selector: str = "button[type='submit'], input[type='submit']"
    success_selector: str = ""
    role: str = "Pengguna"
    sso_domains: list[str] = field(default_factory=list)
    allow_write_paths: list[str] = field(default_factory=list)

    def resolve_password(self) -> str:
        """Read password from environment variable without storing it on disk."""
        if not self.password_env:
            return ""
        value = os.environ.get(self.password_env, "")
        if not value:
            raise RuntimeError(
                f"Environment variable '{self.password_env}' belum di-set atau kosong."
            )
        return value


@dataclass
class BrandingConfig:
    version: str = "1.0"
    author: str = "Tim Dokumentasi"
    primary_color: str = "#1d4ed8"
    logo_path: str = ""


@dataclass
class SafetyConfig:
    read_only: bool = False
    mask_selectors: list[str] = field(default_factory=list)
    spinner_selectors: list[str] = field(
        default_factory=lambda: [
            ".loading",
            ".spinner",
            "[aria-busy='true']",
            ".skeleton",
        ]
    )
    risky_keywords: list[str] = field(
        default_factory=lambda: list(DEFAULT_RISKY_KEYWORDS)
    )
    dismiss_selectors: list[str] = field(default_factory=list)
    dialog_action: str = "accept"  # "accept" | "dismiss"


@dataclass
class ScopeConfig:
    mode: str = "all"  # "all" | "selected"
    modules: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=lambda: ["logout", "keluar"])
    max_pages: int = 10
    max_depth: int = 2  # 1 = halaman utama menu saja, 2+ = rekursif ke tab/form CRUD/detail
    max_subpages: int = 8  # batas sub-halaman/tab/modal CRUD per modul
    allowed_domains: list[str] = field(default_factory=list)


@dataclass
class ScenarioConfig:
    name: str
    goal: str
    module: str = ""
    prerequisites: list[str] = field(default_factory=list)


@dataclass
class AppConfig:
    app_name: str
    base_url: str
    environment: str = "staging"
    language: str = "Indonesia"
    tone: str = "resmi"  # resmi | ramah
    output_dir: Path = Path("./manual-output")
    storage_state_path: Path = Path(".auth/storage_state.json")
    viewport_width: int = 1366
    viewport_height: int = 768
    locale: str = "id-ID"
    auth: AuthConfig = field(default_factory=AuthConfig)
    branding: BrandingConfig = field(default_factory=BrandingConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    scope: ScopeConfig = field(default_factory=ScopeConfig)
    scenarios: list[ScenarioConfig] = field(default_factory=list)
    show_draft_marks: bool = False
    allow_write_in_production_flag: bool = False

    @property
    def allowed_host(self) -> str:
        return urlparse(self.base_url).netloc

    @property
    def allowed_domains(self) -> list[str]:
        if self.scope.allowed_domains:
            return list(self.scope.allowed_domains)
        return [self.allowed_host]


@dataclass
class FormField:
    selector: str
    value: str
    label: str = ""


@dataclass
class StepConfig:
    action: str
    title: str
    description: str = ""
    selector: str = ""
    value: str = ""
    fields: list[FormField] = field(default_factory=list)
    note: str = ""
    note_type: str = "tip"  # "tip" | "warning"
    screenshot: bool = True
    highlight: bool = True
    risky_stop: bool = False
    allow_risky: bool = False
    reviewed: bool = False


@dataclass
class WorkflowConfig:
    name: str
    goal: str = ""
    prerequisites: list[str] = field(default_factory=list)
    steps: list[StepConfig] = field(default_factory=list)


@dataclass
class ModuleConfig:
    id: str
    title: str
    intro: str = ""
    target_role: str = ""
    prerequisites: list[str] = field(default_factory=list)
    workflows: list[WorkflowConfig] = field(default_factory=list)
    setup: list[StepConfig] = field(default_factory=list)
    teardown: list[StepConfig] = field(default_factory=list)


def _read_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"File YAML harus berupa mapping: {path}")
    return data


def _validate_step_dict(
    st_raw: Any,
    source_label: str,
    allowed_domains: list[str] | None = None,
) -> None:
    if not isinstance(st_raw, dict):
        raise ValueError(f"Setiap langkah harus berupa mapping di {source_label}.")

    unknown = set(st_raw.keys()) - _ALLOWED_STEP_KEYS
    if unknown:
        raise ValueError(
            f"Key langkah tidak dikenal di {source_label}: {sorted(unknown)}"
        )

    action = str(st_raw.get("action", "")).lower().strip()
    if action not in VALID_ACTIONS:
        raise ValueError(
            f"Aksi '{action}' tidak valid/ditolak di {source_label}. "
            f"Gunakan salah satu: {sorted(VALID_ACTIONS)}"
        )

    title = str(st_raw.get("title", ""))
    if len(title) > MAX_TITLE_LEN:
        raise ValueError(
            f"Judul langkah melebihi batas {MAX_TITLE_LEN} karakter di {source_label}."
        )

    desc = str(st_raw.get("description", ""))
    if len(desc) > MAX_DESC_LEN:
        raise ValueError(
            f"Deskripsi langkah melebihi batas {MAX_DESC_LEN} karakter di {source_label}."
        )

    note = str(st_raw.get("note", ""))
    if len(note) > MAX_DESC_LEN:
        raise ValueError(
            f"Catatan langkah melebihi batas {MAX_DESC_LEN} karakter di {source_label}."
        )

    selector = str(st_raw.get("selector", ""))
    if len(selector) > MAX_SELECTOR_LEN:
        raise ValueError(
            f"Selector melebihi batas {MAX_SELECTOR_LEN} karakter di {source_label}."
        )

    if action == "goto":
        val = str(st_raw.get("value", "")).strip()
        parsed = urlparse(val)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            if allowed_domains and parsed.netloc not in allowed_domains:
                raise ValueError(
                    f"URL goto '{val}' berada di luar allowed_domains ({allowed_domains}) di {source_label}."
                )
        elif parsed.scheme and parsed.scheme not in {"http", "https"}:
            raise ValueError(
                f"Skema URL goto '{val}' tidak diizinkan di {source_label}."
            )

    fields_raw = st_raw.get("fields", [])
    if fields_raw is not None:
        if not isinstance(fields_raw, list):
            raise ValueError(f"'fields' harus berupa list di {source_label}.")
        for f in fields_raw:
            if not isinstance(f, dict):
                raise ValueError(f"Item 'fields' harus berupa mapping di {source_label}.")
            f_unknown = set(f.keys()) - _ALLOWED_FIELD_KEYS
            if f_unknown:
                raise ValueError(
                    f"Key field tidak dikenal di {source_label}: {sorted(f_unknown)}"
                )
            fsel = str(f.get("selector", ""))
            if not fsel or len(fsel) > MAX_SELECTOR_LEN:
                raise ValueError(
                    f"Selector field tidak valid atau melebihi {MAX_SELECTOR_LEN} karakter di {source_label}."
                )


def validate_module_dict(
    raw: Any,
    source_label: str = "modul",
    allowed_domains: list[str] | None = None,
    max_steps: int = MAX_STEPS_PER_MODULE,
) -> dict[str, Any]:
    """Strictly validate module YAML/JSON dict (from file or LLM)."""
    if not isinstance(raw, dict):
        raise ValueError(f"Struktur modul harus berupa mapping/objek di {source_label}.")

    unknown_mod = set(raw.keys()) - _ALLOWED_MODULE_KEYS
    if unknown_mod:
        raise ValueError(
            f"Key modul tidak dikenal di {source_label}: {sorted(unknown_mod)}"
        )

    workflows = raw.get("workflows", [])
    if not isinstance(workflows, list):
        raise ValueError(f"'workflows' harus berupa list di {source_label}.")

    total_steps = 0
    for wf in workflows:
        if not isinstance(wf, dict):
            raise ValueError(f"Item workflow harus berupa mapping di {source_label}.")
        unknown_wf = set(wf.keys()) - _ALLOWED_WORKFLOW_KEYS
        if unknown_wf:
            raise ValueError(
                f"Key workflow tidak dikenal di {source_label}: {sorted(unknown_wf)}"
            )
        steps = wf.get("steps", [])
        if not isinstance(steps, list):
            raise ValueError(f"'steps' harus berupa list di {source_label}.")
        total_steps += len(steps)
        if total_steps > max_steps:
            raise ValueError(
                f"Jumlah langkah melebihi batas {max_steps} per modul di {source_label}."
            )
        for st in steps:
            _validate_step_dict(st, source_label, allowed_domains=allowed_domains)

    for hook_key in ("setup", "teardown"):
        hook_steps = raw.get(hook_key, [])
        if hook_steps is not None:
            if not isinstance(hook_steps, list):
                raise ValueError(f"'{hook_key}' harus berupa list di {source_label}.")
            for st in hook_steps:
                _validate_step_dict(st, f"{source_label}.{hook_key}", allowed_domains=allowed_domains)

    return raw


def validate_describe_dict(raw: Any) -> dict[str, str]:
    """Validate LLM describe_step output."""
    if not isinstance(raw, dict):
        raise ValueError("Keluaran describe LLM harus berupa objek JSON.")
    allowed = {"title", "description", "note"}
    unknown = set(raw.keys()) - allowed
    if unknown:
        raise ValueError(f"Key tidak dikenal pada keluaran describe LLM: {sorted(unknown)}")
    title = str(raw.get("title", ""))
    desc = str(raw.get("description", ""))
    note = str(raw.get("note", ""))
    if len(title) > MAX_TITLE_LEN:
        raise ValueError(f"Judul melebihi {MAX_TITLE_LEN} karakter.")
    if len(desc) > MAX_DESC_LEN:
        raise ValueError(f"Deskripsi melebihi {MAX_DESC_LEN} karakter.")
    if len(note) > MAX_DESC_LEN:
        raise ValueError(f"Catatan melebihi {MAX_DESC_LEN} karakter.")
    return {"title": title, "description": desc, "note": note}


def load_app_config(
    app_dir: Path,
    allow_write_in_production: bool = False,
) -> AppConfig:
    """Load and validate app.yaml from an app directory."""
    load_dotenv(Path(".env"))
    load_dotenv(app_dir / ".env")
    app_file = app_dir / "app.yaml"
    if not app_file.exists():
        raise FileNotFoundError(f"Konfigurasi aplikasi tidak ditemukan: {app_file}")

    raw = _read_yaml(app_file)
    for required in ("app_name", "base_url"):
        if not raw.get(required):
            raise ValueError(f"Field wajib '{required}' kosong di {app_file}")

    env = str(raw.get("environment", "staging")).lower()
    if env not in VALID_ENVIRONMENTS:
        raise ValueError(
            f"Environment '{env}' tidak valid. Pilih salah satu: {sorted(VALID_ENVIRONMENTS)}"
        )

    parsed_url = urlparse(str(raw["base_url"]))
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise ValueError(f"base_url tidak valid: {raw['base_url']}")

    auth_raw = raw.get("auth") or {}
    auth = AuthConfig(
        username=str(auth_raw.get("username", "")),
        password_env=str(auth_raw.get("password_env", "")),
        login_url=str(auth_raw.get("login_url", "")),
        username_selector=str(
            auth_raw.get("username_selector") or AuthConfig.username_selector
        ),
        password_selector=str(
            auth_raw.get("password_selector") or AuthConfig.password_selector
        ),
        submit_selector=str(
            auth_raw.get("submit_selector") or AuthConfig.submit_selector
        ),
        success_selector=str(auth_raw.get("success_selector", "")),
        role=str(auth_raw.get("role", "Pengguna")),
        sso_domains=[str(d).strip() for d in auth_raw.get("sso_domains", []) if d],
        allow_write_paths=[
            str(p).strip() for p in auth_raw.get("allow_write_paths", []) if p
        ],
    )

    branding_raw = raw.get("branding") or {}
    branding = BrandingConfig(
        version=str(branding_raw.get("version", "1.0")),
        author=str(branding_raw.get("author", "Tim Dokumentasi")),
        primary_color=str(branding_raw.get("primary_color", "#1d4ed8")),
        logo_path=str(branding_raw.get("logo_path", "")),
    )

    document_raw = raw.get("document") or {}
    show_draft_marks = bool(document_raw.get("show_draft_marks", False))

    safety_raw = raw.get("safety") or {}
    # Production ALWAYS forces read_only=True unless explicitly overridden via CLI flag
    if env == "produksi" and not allow_write_in_production:
        read_only = True
    else:
        read_only = bool(safety_raw.get("read_only", env == "produksi"))

    risky_kw_raw = safety_raw.get("risky_keywords")
    risky_keywords = (
        [str(k).strip().lower() for k in risky_kw_raw if str(k).strip()]
        if risky_kw_raw is not None
        else list(DEFAULT_RISKY_KEYWORDS)
    )

    safety = SafetyConfig(
        read_only=read_only,
        mask_selectors=list(safety_raw.get("mask_selectors", [])),
        spinner_selectors=list(
            safety_raw.get(
                "spinner_selectors",
                [".loading", ".spinner", "[aria-busy='true']", ".skeleton"],
            )
        ),
        risky_keywords=risky_keywords,
        dismiss_selectors=[str(s) for s in safety_raw.get("dismiss_selectors", []) if s],
        dialog_action=str(safety_raw.get("dialog_action", "accept")).lower(),
    )

    viewport_raw = raw.get("viewport") or {}
    llm_raw = raw.get("llm") or {}
    provider = str(
        os.environ.get("LLM_PROVIDER") or llm_raw.get("provider", "openai")
    ).lower()
    if provider not in VALID_LLM_PROVIDERS:
        raise ValueError(
            f"LLM provider '{provider}' tidak valid. Pilih salah satu: {sorted(VALID_LLM_PROVIDERS)}"
        )
    llm = LLMConfig(
        provider=provider,
        model=str(os.environ.get("LLM_MODEL") or llm_raw.get("model", "gpt-4o-mini")),
        api_key_env=str(llm_raw.get("api_key_env", "LLM_API_KEY")),
        base_url=str(
            os.environ.get("LLM_BASE_URL") or llm_raw.get("base_url", "")
        ).rstrip("/"),
        temperature=float(llm_raw.get("temperature", 0.2)),
        max_calls=int(llm_raw.get("max_calls", 50)),
        timeout_seconds=int(llm_raw.get("timeout_seconds", 60)),
    )

    scope_raw = raw.get("scope") or {}
    scope_mode = str(scope_raw.get("mode", "all")).lower()
    if scope_mode not in VALID_SCOPE_MODES:
        raise ValueError(
            f"scope.mode '{scope_mode}' tidak valid. Pilih salah satu: {sorted(VALID_SCOPE_MODES)}"
        )
    allowed_domains_raw = scope_raw.get("allowed_domains")
    allowed_domains = (
        [str(d).strip() for d in allowed_domains_raw if str(d).strip()]
        if allowed_domains_raw
        else [parsed_url.netloc]
    )
    scope = ScopeConfig(
        mode=scope_mode,
        modules=[str(m) for m in scope_raw.get("modules", [])],
        exclude=[str(e) for e in scope_raw.get("exclude", ["logout", "keluar"])],
        max_pages=int(scope_raw.get("max_pages", 10)),
        max_depth=max(1, int(scope_raw.get("max_depth", 2))),
        max_subpages=max(0, int(scope_raw.get("max_subpages", 8))),
        allowed_domains=allowed_domains,
    )

    scenarios: list[ScenarioConfig] = []
    for sc_raw in raw.get("scenarios") or []:
        if isinstance(sc_raw, dict) and sc_raw.get("name") and sc_raw.get("goal"):
            scenarios.append(
                ScenarioConfig(
                    name=str(sc_raw["name"]),
                    goal=str(sc_raw["goal"]),
                    module=str(sc_raw.get("module", "")),
                    prerequisites=[str(p) for p in sc_raw.get("prerequisites", [])],
                )
            )

    output_dir = Path(raw.get("output_dir", "./manual-output"))
    slug = app_dir.name or "app"
    storage_state_path = Path(
        raw.get("storage_state_path", f".auth/{slug}_state.json")
    )

    # Ensure storage_state is never placed inside output_dir
    try:
        storage_state_path.resolve().relative_to(output_dir.resolve())
        raise ValueError(
            "storage_state_path tidak boleh berada di dalam output_dir demi keamanan."
        )
    except ValueError as exc:
        if "tidak boleh" in str(exc):
            raise

    tone = str(raw.get("tone", "resmi")).lower()
    if tone not in {"resmi", "ramah"}:
        raise ValueError(f"tone '{tone}' tidak valid. Pilih salah satu: ['ramah', 'resmi']")

    return AppConfig(
        app_name=str(raw["app_name"]),
        base_url=str(raw["base_url"]).rstrip("/"),
        environment=env,
        language=str(raw.get("language", "Indonesia")),
        tone=tone,
        output_dir=output_dir,
        storage_state_path=storage_state_path,
        viewport_width=int(viewport_raw.get("width", 1366)),
        viewport_height=int(viewport_raw.get("height", 768)),
        locale=str(raw.get("locale", "id-ID")),
        auth=auth,
        branding=branding,
        safety=safety,
        llm=llm,
        scope=scope,
        scenarios=scenarios,
        show_draft_marks=show_draft_marks,
        allow_write_in_production_flag=allow_write_in_production,
    )


def _parse_step_config(st_raw: dict[str, Any]) -> StepConfig:
    action = str(st_raw.get("action", "")).lower().strip()
    fields = [
        FormField(
            selector=str(f["selector"]),
            value=str(f.get("value", "")),
            label=str(f.get("label", "")),
        )
        for f in st_raw.get("fields", [])
    ]
    default_shot = action != "setup"
    return StepConfig(
        action=action,
        title=str(st_raw.get("title", "")),
        description=str(st_raw.get("description", "")),
        selector=str(st_raw.get("selector", "")),
        value=str(st_raw.get("value", "")),
        fields=fields,
        note=str(st_raw.get("note", "")),
        note_type=str(st_raw.get("note_type", "tip")),
        screenshot=bool(st_raw.get("screenshot", default_shot)),
        highlight=bool(st_raw.get("highlight", default_shot)),
        risky_stop=bool(st_raw.get("risky_stop", action == "note_only")),
        allow_risky=bool(st_raw.get("allow_risky", False)),
        reviewed=bool(st_raw.get("reviewed", False)),
    )


def load_module_config(
    module_file: Path,
    allowed_domains: list[str] | None = None,
) -> ModuleConfig:
    """Load and strictly validate a single module YAML file."""
    raw = _read_yaml(module_file)
    validate_module_dict(raw, source_label=str(module_file), allowed_domains=allowed_domains)
    module_id = str(raw.get("id") or module_file.stem)
    title = str(raw.get("title") or module_id.replace("-", " ").title())

    workflows: list[WorkflowConfig] = []
    for wf_raw in raw.get("workflows", []):
        steps = [_parse_step_config(st_raw) for st_raw in wf_raw.get("steps", [])]
        workflows.append(
            WorkflowConfig(
                name=str(wf_raw.get("name", "Alur Utama")),
                goal=str(wf_raw.get("goal", "")),
                prerequisites=list(wf_raw.get("prerequisites", [])),
                steps=steps,
            )
        )

    setup_steps = [_parse_step_config(st) for st in (raw.get("setup") or [])]
    teardown_steps = [_parse_step_config(st) for st in (raw.get("teardown") or [])]

    return ModuleConfig(
        id=module_id,
        title=title,
        intro=str(raw.get("intro", "")),
        target_role=str(raw.get("target_role", "")),
        prerequisites=list(raw.get("prerequisites", [])),
        workflows=workflows,
        setup=setup_steps,
        teardown=teardown_steps,
    )


def load_all_modules(
    app_dir: Path,
    module_names: list[str] | None = None,
    allowed_domains: list[str] | None = None,
) -> list[ModuleConfig]:
    """Load all or selected module YAML files from apps/<app>/modules/."""
    modules_dir = app_dir / "modules"
    if not modules_dir.exists():
        raise FileNotFoundError(f"Folder modul tidak ditemukan: {modules_dir}")

    if module_names:
        files = [modules_dir / f"{name}.yaml" for name in module_names]
        for f in files:
            if not f.exists():
                raise FileNotFoundError(f"Modul tidak ditemukan: {f}")
    else:
        files = sorted(modules_dir.glob("*.yaml"))

    return [load_module_config(f, allowed_domains=allowed_domains) for f in files]
