"""Markdown execution logger -> <output_dir>/log.md and secret redaction."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path


_QUERY_SECRET_RE = re.compile(
    r"([?&](?:token|access_token|refresh_token|id_token|api_key|apikey|key|password|passwd|pwd|secret|auth|session|sid)=)([^&\s\"']+)",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]{8,}", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}\b")
_KV_SECRET_RE = re.compile(
    r"((?:password|passwd|pwd|api_key|apikey|secret|token)\s*[:=]\s*[\"']?)([^\s\"',;}]+)",
    re.IGNORECASE,
)


def redact(text: str, secrets: list[str] | None = None) -> str:
    """Mask passwords, tokens, JWTs, sensitive query params, and explicit secrets."""
    if not text:
        return text
    out = str(text)
    if secrets:
        for secret in secrets:
            if secret and len(secret) >= 3:
                out = out.replace(secret, "[REDACTED]")
    out = _JWT_RE.sub("[REDACTED_JWT]", out)
    out = _BEARER_RE.sub(r"\1[REDACTED]", out)
    out = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", out)
    out = _KV_SECRET_RE.sub(r"\1[REDACTED]", out)
    return out


class ManualLogger:
    """Append-only markdown logger for phases, skipped steps, and assumptions."""

    def __init__(self, output_dir: Path, secrets: list[str] | None = None) -> None:
        self.output_dir = output_dir
        self.log_path = output_dir / "log.md"
        self._secrets: list[str] = [s for s in (secrets or []) if s]
        self.output_dir.mkdir(parents=True, exist_ok=True)
        if not self.log_path.exists():
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self.log_path.write_text(
                f"# Log Eksekusi Manual Book\n\nDimulai: {now}\n\n",
                encoding="utf-8",
            )

    def add_secret(self, secret: str) -> None:
        if secret and secret not in self._secrets:
            self._secrets.append(secret)

    def log_phase(self, phase: str, summary: str) -> None:
        """Write a concise 2-3 line phase summary."""
        ts = datetime.now().strftime("%H:%M:%S")
        safe_phase = redact(phase, self._secrets)
        safe_summary = redact(summary.strip(), self._secrets)
        entry = f"## [{ts}] {safe_phase}\n\n{safe_summary}\n\n"
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(entry)

    def log_event(self, level: str, message: str) -> None:
        """Write a single bullet event (INFO, WARN, SKIP, RISKY_STOP, ERROR)."""
        ts = datetime.now().strftime("%H:%M:%S")
        safe_msg = redact(message, self._secrets)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"- **[{ts}] {level}:** {safe_msg}\n")
