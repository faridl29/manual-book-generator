"""Quality Assurance (QA) checks for captured manual book steps and screenshots."""

from __future__ import annotations

import hashlib
import re
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .browser import ModuleResult
from .config import AppConfig


_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?:\+?62|0)[-\s]?\d{2,4}[-\s]?\d{3,4}[-\s]?\d{3,5}\b")
_LONG_DIGITS_RE = re.compile(r"\b\d{10,}\b")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}\b")


@dataclass
class QAFinding:
    severity: str  # "error" | "warning"
    module_id: str
    step_number: int | None
    message: str


@dataclass
class QAReport:
    findings: list[QAFinding] = field(default_factory=list)
    unreviewed_count: int = 0
    total_steps: int = 0
    report_path: Path | None = None

    @property
    def errors(self) -> list[QAFinding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> list[QAFinding]:
        return [f for f in self.findings if f.severity == "warning"]


def _is_png_uniform(png_path: Path) -> bool:
    """Detect blank/solid-color PNG using stdlib struct + zlib (no external deps)."""
    try:
        data = png_path.read_bytes()
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            return False
        pos = 8
        idat_chunks: list[bytes] = []
        while pos + 8 <= len(data):
            length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
            chunk_data = data[pos + 8 : pos + 8 + length]
            pos += 12 + length
            if ctype == b"IDAT":
                idat_chunks.append(chunk_data)
            elif ctype == b"IEND":
                break
        if not idat_chunks:
            return True
        raw = zlib.decompress(b"".join(idat_chunks))
        step = max(1, len(raw) // 4096)
        sample = raw[::step]
        return len(set(sample)) <= 4
    except Exception:
        return False


def _has_pii_pattern(text: str) -> str | None:
    if not text:
        return None
    if _JWT_RE.search(text):
        return "JWT/token"
    if _EMAIL_RE.search(text):
        return "alamat email"
    if _PHONE_RE.search(text):
        return "nomor telepon"
    if _LONG_DIGITS_RE.search(text):
        return "deretan angka panjang (NIK/rekening)"
    return None


def run_qa(
    app: AppConfig,
    module_results: list[ModuleResult],
    vision: bool = False,
    llm_client: Any = None,
) -> QAReport:
    """Run automated QA checks and write <output_dir>/qa_report.md."""
    report = QAReport()
    seen_hashes: dict[str, str] = {}

    for mr in module_results:
        mod_id = mr.module.id
        mod_dir = app.output_dir / mod_id
        expected_num = 1
        seen_titles: set[str] = set()

        for step in mr.steps:
            report.total_steps += 1
            if not getattr(step, "reviewed", False):
                report.unreviewed_count += 1

            # 1. Step numbering sequence
            if step.number != expected_num:
                report.findings.append(
                    QAFinding(
                        "error",
                        mod_id,
                        step.number,
                        f"Nomor langkah melompat: diharapkan {expected_num}, ditemukan {step.number}.",
                    )
                )
            expected_num = step.number + 1

            # 2. Title checks
            title_clean = (step.title or "").strip()
            if not title_clean:
                report.findings.append(
                    QAFinding("error", mod_id, step.number, "Judul langkah kosong.")
                )
            else:
                key = f"{step.workflow_name}::{title_clean.lower()}"
                if key in seen_titles:
                    report.findings.append(
                        QAFinding(
                            "warning",
                            mod_id,
                            step.number,
                            f"Judul langkah terduplikasi: '{title_clean}'.",
                        )
                    )
                seen_titles.add(key)

            # 3. Selector failure check
            if getattr(step, "selector_failed", False):
                report.findings.append(
                    QAFinding(
                        "error",
                        mod_id,
                        step.number,
                        f"Selector gagal ditemukan saat eksekusi: '{step.selector}'.",
                    )
                )

            # 4. Loading indicator check
            if getattr(step, "loading_detected", False):
                report.findings.append(
                    QAFinding(
                        "warning",
                        mod_id,
                        step.number,
                        "Indikasi layar masih loading (spinner/skeleton) saat screenshot diambil.",
                    )
                )

            # 5. PII pattern check in manual text
            for field_name, txt in (
                ("title", step.title),
                ("description", step.description),
                ("note", step.note),
            ):
                pii_hit = _has_pii_pattern(txt)
                if pii_hit:
                    report.findings.append(
                        QAFinding(
                            "error",
                            mod_id,
                            step.number,
                            f"Terdeteksi pola PII/rahasia ({pii_hit}) pada {field_name}.",
                        )
                    )

            # 6. Screenshot checks
            if step.skipped:
                continue

            if not step.screenshot_rel:
                report.findings.append(
                    QAFinding(
                        "error",
                        mod_id,
                        step.number,
                        "Langkah aktif tidak memiliki gambar screenshot.",
                    )
                )
                continue

            shot_path = mod_dir / step.screenshot_rel
            if not shot_path.exists():
                report.findings.append(
                    QAFinding(
                        "error",
                        mod_id,
                        step.number,
                        f"File screenshot tidak ditemukan: {shot_path}.",
                    )
                )
                continue

            size = shot_path.stat().st_size
            if size < 500:
                report.findings.append(
                    QAFinding(
                        "error",
                        mod_id,
                        step.number,
                        f"Ukuran screenshot tidak wajar/kosong ({size} byte).",
                    )
                )
            elif _is_png_uniform(shot_path):
                report.findings.append(
                    QAFinding(
                        "error",
                        mod_id,
                        step.number,
                        "Screenshot tampak kosong/hampir seragam (solid color).",
                    )
                )

            digest = hashlib.sha256(shot_path.read_bytes()).hexdigest()
            if digest in seen_hashes:
                report.findings.append(
                    QAFinding(
                        "warning",
                        mod_id,
                        step.number,
                        f"Screenshot duplikat identik dengan {seen_hashes[digest]}.",
                    )
                )
            else:
                seen_hashes[digest] = f"{mod_id}#{step.number}"

            # 7. Optional Vision QA check
            if vision and llm_client is not None:
                try:
                    prompt = (
                        f"Nilai gambar ini: apakah screenshot sesuai dengan judul '{step.title}' "
                        f"dan deskripsi '{step.description}'? Balas singkat 'SESUAI' atau 'TIDAK SESUAI: <alasan>'."
                    )
                    verdict = llm_client.generate_text(prompt, image_path=shot_path).strip()
                    if verdict.upper().startswith("TIDAK"):
                        report.findings.append(
                            QAFinding(
                                "warning",
                                mod_id,
                                step.number,
                                f"Vision QA: {verdict}",
                            )
                        )
                except Exception as exc:
                    report.findings.append(
                        QAFinding(
                            "warning",
                            mod_id,
                            step.number,
                            f"Vision QA gagal dijalankan: {exc}",
                        )
                    )

    app.output_dir.mkdir(parents=True, exist_ok=True)
    report_path = app.output_dir / "qa_report.md"
    lines = [
        f"# Laporan QA Manual Book — {app.app_name}",
        "",
        f"- **Total langkah diperiksa:** {report.total_steps}",
        f"- **Error:** {len(report.errors)}",
        f"- **Warning:** {len(report.warnings)}",
        f"- **Langkah belum `reviewed`:** {report.unreviewed_count}",
        "",
        "## Daftar Temuan",
        "",
    ]
    if not report.findings:
        lines.append("Tidak ada temuan error maupun warning.")
    else:
        for f in report.findings:
            loc = f"[{f.module_id}#{f.step_number}]" if f.step_number is not None else f"[{f.module_id}]"
            lines.append(f"- **{f.severity.upper()}** {loc} {f.message}")

    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    report.report_path = report_path
    return report
