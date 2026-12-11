"""HTML and PDF manual book builder using Jinja2 and Playwright."""

from __future__ import annotations

import base64
import html
import json
import mimetypes
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .browser import CapturedStep, ModuleResult
from .config import AppConfig, ModuleConfig, WorkflowConfig


_BULAN_ID = [
    "",
    "Januari",
    "Februari",
    "Maret",
    "April",
    "Mei",
    "Juni",
    "Juli",
    "Agustus",
    "September",
    "Oktober",
    "November",
    "Desember",
]


def _format_tanggal_id(dt: datetime | None = None) -> str:
    now = dt or datetime.now()
    return f"{now.day:02d} {_BULAN_ID[now.month]} {now.year}"


_BASE_CSS = """
:root {
  --primary: {{PRIMARY_COLOR}};
  --text: #1e293b;
  --muted: #475569;
  --border: #cbd5e1;
  --bg-soft: #f8fafc;
}
* { box-sizing: border-box; }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  color: var(--text);
  font-size: 10.5pt;
  line-height: 1.6;
  margin: 0;
  padding: 0;
  background: #ffffff;
}
.container {
  max-width: 900px;
  margin: 0 auto;
  padding: 24px 20px;
}
.cover {
  min-height: 235mm;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  border-top: 10px solid var(--primary);
  border-bottom: 4px solid var(--primary);
  padding: 48px 36px 36px;
  background: linear-gradient(180deg, #f8fafc 0%, #ffffff 45%);
  page-break-after: always;
}
.cover-top img.logo {
  max-height: 68px;
  margin-bottom: 28px;
  display: block;
}
.cover-kicker {
  font-size: 0.85rem;
  font-weight: 700;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--primary);
  margin-bottom: 12px;
}
.cover h1 {
  font-size: 2.3rem;
  line-height: 1.2;
  margin: 0 0 12px 0;
  color: #0f172a;
}
.cover .subtitle {
  font-size: 1.15rem;
  color: var(--muted);
  margin-bottom: 32px;
  padding-bottom: 20px;
  border-bottom: 1px solid var(--border);
}
.meta-table, .rev-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.92rem;
  margin-top: 12px;
}
.meta-table th, .meta-table td, .rev-table th, .rev-table td {
  border: 1px solid var(--border);
  padding: 8px 12px;
  text-align: left;
  vertical-align: top;
}
.meta-table th, .rev-table th {
  background: var(--bg-soft);
  color: #0f172a;
  font-weight: 600;
}
.meta-table th {
  width: 34%;
}
.doc-control {
  margin-bottom: 28px;
}
.doc-control h2, .toc h2 {
  font-size: 1.25rem;
  margin: 0 0 12px 0;
  padding-bottom: 6px;
  border-bottom: 2px solid var(--primary);
  color: var(--primary);
}
.toc {
  margin-bottom: 36px;
  page-break-after: always;
}
.toc ul {
  list-style: none;
  padding-left: 0;
  margin: 0;
}
.toc li.toc-chapter {
  padding: 7px 0;
  border-bottom: 1px dashed var(--border);
  font-weight: 600;
}
.toc li.toc-sub {
  padding: 4px 0 4px 20px;
  font-size: 0.92rem;
  color: var(--muted);
  border-bottom: 1px dotted #e2e8f0;
}
.toc a {
  text-decoration: none;
  color: inherit;
}
.module-section {
  margin-bottom: 40px;
  page-break-before: always;
}
.module-header {
  border-bottom: 2px solid var(--primary);
  padding-bottom: 8px;
  margin-bottom: 16px;
}
.chapter-label {
  font-size: 0.8rem;
  font-weight: 700;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--primary);
  margin-bottom: 2px;
}
.module-header h2 {
  margin: 0;
  font-size: 1.5rem;
  color: #0f172a;
}
.intro-box {
  background: var(--bg-soft);
  padding: 14px 18px;
  border-radius: 6px;
  border-left: 4px solid var(--primary);
  margin-bottom: 22px;
}
.intro-box p {
  margin: 6px 0;
}
.workflow-title {
  margin: 24px 0 12px;
  font-size: 1.15rem;
  color: #0f172a;
  padding-bottom: 4px;
  border-bottom: 1px solid #e2e8f0;
}
.step-card {
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 16px 18px;
  margin-bottom: 18px;
  break-inside: avoid;
  page-break-inside: avoid;
}
.step-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 6px;
}
.step-num {
  background: var(--primary);
  color: #ffffff;
  font-weight: 700;
  width: 24px;
  height: 24px;
  border-radius: 9999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 0.85rem;
  flex-shrink: 0;
}
.step-title {
  font-size: 1.02rem;
  font-weight: 700;
  margin: 0;
}
.step-desc {
  margin: 6px 0 12px;
  text-align: justify;
}
figure.step-figure {
  margin: 0;
}
.step-shot {
  width: 100%;
  border: 1px solid var(--border);
  border-radius: 4px;
  display: block;
}
figcaption.step-caption {
  margin-top: 6px;
  font-size: 0.85rem;
  color: var(--muted);
  text-align: center;
  font-style: italic;
}
.note {
  margin-top: 12px;
  padding: 9px 12px;
  border-radius: 4px;
  font-size: 0.9rem;
}
.note.tip {
  background: #eff6ff;
  border-left: 4px solid #2563eb;
}
.note.warning {
  background: #fef3c7;
  border-left: 4px solid #d97706;
}
.draft-badge {
  font-size: 0.72rem;
  font-weight: 600;
  color: #92400e;
  background: #fef3c7;
  border: 1px solid #fcd34d;
  border-radius: 9999px;
  padding: 2px 8px;
  margin-left: auto;
}
code {
  background: #f1f5f9;
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 0.9em;
}
@media print {
  .container { padding: 0; max-width: 100%; }
  .cover { min-height: 245mm; }
}
"""


_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_CODE_RE = re.compile(r"`([^`]+)`")


def _resolve_logo_src(logo_path: str) -> str:
    """Embed local logo files as base64 data URIs so paths never break across subfolder depths."""
    if not logo_path:
        return ""
    if logo_path.startswith("data:"):
        return logo_path
    p = Path(logo_path)
    if p.exists() and p.is_file():
        mime, _ = mimetypes.guess_type(str(p))
        mime = mime or "image/png"
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{b64}"
    return logo_path


def _format_inline_markup(text: str) -> str:
    """Escape HTML first, then convert only whitelisted **bold** and `code` markup."""
    escaped = html.escape(str(text), quote=True)
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _CODE_RE.sub(r"<code>\1</code>", escaped)
    return escaped


def _render_module_html(
    mod_res: ModuleResult,
    chapter_num: int = 1,
    shot_prefix: str = "",
    show_draft_marks: bool = False,
) -> tuple[str, list[tuple[str, str]]]:
    """Render one module section and return (html_str, [(anchor_id, sub_heading_text)])."""
    mod = mod_res.module
    sub_toc: list[tuple[str, str]] = []
    parts: list[str] = [
        f'<section class="module-section" id="mod-{html.escape(mod.id)}">',
        '<div class="module-header">',
        f'<div class="chapter-label">BAB {chapter_num}</div>',
        f'<h2>{_format_inline_markup(mod.title)}</h2>',
        '</div>',
        '<div class="intro-box">',
    ]
    if mod.intro:
        parts.append(f"<p>{_format_inline_markup(mod.intro)}</p>")
    if mod.target_role:
        parts.append(
            f"<p><strong>Peran Pengguna:</strong> {_format_inline_markup(mod.target_role)}</p>"
        )
    if mod.prerequisites:
        prereqs = ", ".join(_format_inline_markup(p) for p in mod.prerequisites)
        parts.append(f"<p><strong>Prasyarat:</strong> {prereqs}</p>")
    parts.append("</div>")

    current_wf = None
    wf_idx = 0
    fig_idx = 0
    visible_num = 0
    for step in mod_res.steps:
        if step.skipped:
            continue
        visible_num += 1
        if step.workflow_name != current_wf:
            current_wf = step.workflow_name
            wf_idx += 1
            anchor = f"mod-{mod.id}-wf-{wf_idx}"
            heading_label = f"{chapter_num}.{wf_idx} {current_wf}"
            sub_toc.append((anchor, heading_label))
            parts.append(
                f'<h3 class="workflow-title" id="{html.escape(anchor)}">{_format_inline_markup(heading_label)}</h3>'
            )

        parts.append('<div class="step-card">')
        parts.append('<div class="step-head">')
        parts.append(f'<span class="step-num">{visible_num}</span>')
        parts.append(f'<h4 class="step-title">{_format_inline_markup(step.title)}</h4>')
        if show_draft_marks and not getattr(step, "reviewed", False):
            parts.append('<span class="draft-badge">Draf</span>')
        parts.append("</div>")
        if step.description:
            parts.append(f'<p class="step-desc">{_format_inline_markup(step.description)}</p>')
        if step.screenshot_rel:
            fig_idx += 1
            src = f"{shot_prefix}{step.screenshot_rel}"
            plain_title = _BOLD_RE.sub(r"\1", step.title)
            parts.append('<figure class="step-figure">')
            parts.append(
                f'<img class="step-shot" src="{html.escape(src, quote=True)}" alt="{html.escape(plain_title, quote=True)}" />'
            )
            parts.append(
                f'<figcaption class="step-caption">Gambar {chapter_num}.{fig_idx} &mdash; {html.escape(plain_title)}</figcaption>'
            )
            parts.append("</figure>")
        if step.note:
            cls = "warning" if step.note_type == "warning" else "tip"
            label = "Perhatian" if cls == "warning" else "Catatan"
            parts.append(
                f'<div class="note {cls}"><strong>{label}:</strong> {_format_inline_markup(step.note)}</div>'
            )
        parts.append("</div>")

    parts.append("</section>")
    return "\n".join(parts), sub_toc


def _render_appendix_html(app: AppConfig, module_results: list[ModuleResult]) -> str:
    """Render formal appendix with safety notes and common troubleshooting guidance."""
    risky_items: list[str] = []
    for mr in module_results:
        for st in mr.steps:
            if getattr(st, "risky_stopped", False) and not st.skipped:
                plain = _BOLD_RE.sub(r"\1", st.title)
                risky_items.append(
                    f"<li><strong>{html.escape(mr.module.title)}</strong> &mdash; {html.escape(plain)}</li>"
                )

    risky_block = ""
    if risky_items:
        joined = "\n".join(risky_items[:20])
        risky_block = (
            "<h3>A.2 Tindakan Berdampak Permanen yang Tidak Dieksekusi Otomatis</h3>"
            "<p>Demi menjaga integritas data sistem, langkah-langkah berikut hanya didokumentasikan secara visual dan tekstual tanpa mengeksekusi perubahan permanen:</p>"
            f"<ul>{joined}</ul>"
        )

    return f"""<section class="module-section" id="lampiran-a">
  <div class="module-header">
    <div class="chapter-label">LAMPIRAN</div>
    <h2>Penanganan Kendala Umum &amp; Catatan Keamanan</h2>
  </div>
  <h3>A.1 Panduan Penanganan Kendala Umum</h3>
  <table class="rev-table">
    <thead>
      <tr><th>Kondisi / Pesan Sistem</th><th>Penyebab Umum</th><th>Tindakan Penyelesaian</th></tr>
    </thead>
    <tbody>
      <tr>
        <td>Sesi berakhir / dialihkan kembali ke halaman masuk</td>
        <td>Masa aktif sesi autentikasi telah habis karena tidak ada aktivitas.</td>
        <td>Masuk kembali menggunakan akun resmi yang terdaftar dan pastikan kredensial sesuai.</td>
      </tr>
      <tr>
        <td>Menu atau tombol aksi tidak tersedia pada layar</td>
        <td>Peran akun tidak memiliki hak akses terhadap modul atau tindakan terkait.</td>
        <td>Hubungi Administrator Sistem untuk verifikasi kewenangan peran akun pada aplikasi {html.escape(app.app_name)}.</td>
      </tr>
      <tr>
        <td>Data tidak termuat sempurna atau indikator pemuatan tertahan</td>
        <td>Gangguan jaringan sementara atau layanan sumber data sedang sibuk.</td>
        <td>Muat ulang halaman atau gunakan tombol pembaruan data pada modul terkait.</td>
      </tr>
    </tbody>
  </table>
  {risky_block}
</section>"""


def render_document_html(
    app: AppConfig,
    title: str,
    module_results: list[ModuleResult],
    combined: bool = False,
) -> str:
    """Render a complete standalone HTML manual (single module or combined book)."""
    css = _BASE_CSS.replace("{{PRIMARY_COLOR}}", app.branding.primary_color)
    date_str = _format_tanggal_id()

    logo_html = ""
    if app.branding.logo_path:
        resolved_logo = _resolve_logo_src(app.branding.logo_path)
        logo_html = f'<img class="logo" src="{html.escape(resolved_logo, quote=True)}" alt="Logo" />'

    toc_lines: list[str] = []
    body_sections_list: list[str] = []
    for idx, mr in enumerate(module_results, start=1):
        sec_html, sub_toc = _render_module_html(
            mr,
            chapter_num=idx,
            shot_prefix=f"{mr.module.id}/" if combined else "",
            show_draft_marks=app.show_draft_marks,
        )
        body_sections_list.append(sec_html)
        toc_lines.append(
            f'<li class="toc-chapter"><a href="#mod-{html.escape(mr.module.id)}">BAB {idx} &mdash; {html.escape(mr.module.title)}</a></li>'
        )
        for anchor, sub_label in sub_toc:
            toc_lines.append(
                f'<li class="toc-sub"><a href="#{html.escape(anchor)}">{html.escape(sub_label)}</a></li>'
            )

    if combined:
        body_sections_list.append(_render_appendix_html(app, module_results))
        toc_lines.append(
            '<li class="toc-chapter"><a href="#lampiran-a">LAMPIRAN &mdash; Penanganan Kendala Umum &amp; Catatan Keamanan</a></li>'
        )

    toc_items = "\n".join(toc_lines)
    body_sections = "\n".join(body_sections_list)

    return f"""<!DOCTYPE html>
<html lang="id">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(title)}</title>
  <style>{css}</style>
</head>
<body>
  <div class="container">
    <header class="cover">
      <div class="cover-top">
        {logo_html}
        <div class="cover-kicker">Dokumen Panduan Pengguna</div>
        <h1>{html.escape(title)}</h1>
        <div class="subtitle">Aplikasi {html.escape(app.app_name)}</div>
      </div>
      <div class="cover-bottom">
        <table class="meta-table">
          <tr><th>Nama Aplikasi</th><td>{html.escape(app.app_name)}</td></tr>
          <tr><th>Versi Dokumen</th><td>{html.escape(app.branding.version)}</td></tr>
          <tr><th>Tanggal Penyusunan</th><td>{html.escape(date_str)}</td></tr>
          <tr><th>Penyusun</th><td>{html.escape(app.branding.author)}</td></tr>
          <tr><th>Lingkungan</th><td>{html.escape(app.environment.capitalize())}</td></tr>
        </table>
      </div>
    </header>

    <section class="doc-control">
      <h2>Pengendalian &amp; Riwayat Revisi Dokumen</h2>
      <table class="rev-table">
        <thead>
          <tr><th>Versi</th><th>Tanggal</th><th>Penyusun</th><th>Keterangan</th></tr>
        </thead>
        <tbody>
          <tr>
            <td>{html.escape(app.branding.version)}</td>
            <td>{html.escape(date_str)}</td>
            <td>{html.escape(app.branding.author)}</td>
            <td>Penyusunan dokumen panduan pengguna aplikasi {html.escape(app.app_name)}.</td>
          </tr>
        </tbody>
      </table>
    </section>

    <nav class="toc">
      <h2>Daftar Isi</h2>
      <ul>
        {toc_items}
      </ul>
    </nav>

    <main>
      {body_sections}
    </main>
  </div>
</body>
</html>
"""


def html_to_pdf(
    html_path: Path,
    pdf_path: Path,
    header_title: str = "",
    app_name: str = "",
) -> None:
    """Render an HTML file to PDF via Playwright Chromium with formal header/footer and page numbers."""
    from playwright.sync_api import sync_playwright

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    safe_header = html.escape(header_title or "Dokumen Panduan Pengguna")
    safe_footer_left = html.escape(
        f"Dokumen Panduan Pengguna — {app_name}" if app_name else "Dokumen Panduan Pengguna"
    )
    header_tmpl = (
        '<div style="width:100%;font-size:8px;color:#64748b;padding:0 15mm;'
        'border-bottom:0.5px solid #cbd5e1;padding-bottom:4px;display:flex;justify-content:space-between;">'
        f'<span>{safe_header}</span><span></span></div>'
    )
    footer_tmpl = (
        '<div style="width:100%;font-size:8px;color:#64748b;padding:0 15mm;'
        'border-top:0.5px solid #cbd5e1;padding-top:4px;display:flex;justify-content:space-between;">'
        f'<span>{safe_footer_left}</span>'
        '<span>Halaman <span class="pageNumber"></span> dari <span class="totalPages"></span></span></div>'
    )

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(java_script_enabled=False)

        def _block_external(route: Any) -> None:
            scheme = urlparse(route.request.url).scheme.lower()
            if scheme in {"file", "data"}:
                route.continue_()
            else:
                route.abort()

        context.route("**/*", _block_external)
        page = context.new_page()
        page.goto(html_path.resolve().as_uri(), wait_until="load")
        page.pdf(
            path=str(pdf_path),
            format="A4",
            print_background=True,
            display_header_footer=True,
            header_template=header_tmpl,
            footer_template=footer_tmpl,
            margin={"top": "22mm", "right": "15mm", "bottom": "22mm", "left": "15mm"},
        )
        context.close()
        browser.close()


def build_documents(
    app: AppConfig,
    module_results: list[ModuleResult],
    render_pdf: bool = True,
) -> list[Path]:
    """Write per-module and combined HTML (+ optional PDF) files."""
    generated: list[Path] = []
    app.output_dir.mkdir(parents=True, exist_ok=True)

    for mr in module_results:
        mod_dir = app.output_dir / mr.module.id
        mod_dir.mkdir(parents=True, exist_ok=True)
        html_path = mod_dir / "manual.html"
        html_path.write_text(
            render_document_html(
                app,
                title=f"Panduan Modul {mr.module.title}",
                module_results=[mr],
                combined=False,
            ),
            encoding="utf-8",
        )
        generated.append(html_path)

        if render_pdf:
            pdf_path = mod_dir / "manual.pdf"
            html_to_pdf(
                html_path,
                pdf_path,
                header_title=f"Panduan Modul {mr.module.title}",
                app_name=app.app_name,
            )
            generated.append(pdf_path)

    combined_html = app.output_dir / "manual-lengkap.html"
    combined_html.write_text(
        render_document_html(
            app,
            title=f"Buku Panduan {app.app_name}",
            module_results=module_results,
            combined=True,
        ),
        encoding="utf-8",
    )
    generated.append(combined_html)

    if render_pdf:
        combined_pdf = app.output_dir / "manual-lengkap.pdf"
        html_to_pdf(
            combined_html,
            combined_pdf,
            header_title=f"Buku Panduan {app.app_name}",
            app_name=app.app_name,
        )
        generated.append(combined_pdf)

    return generated


def load_captured_results(app: AppConfig, modules: list[ModuleConfig]) -> list[ModuleResult]:
    """Load previously captured steps from <output_dir>/<module>/captured.json for rebuilds."""
    results: list[ModuleResult] = []
    for mod in modules:
        meta_path = app.output_dir / mod.id / "captured.json"
        if not meta_path.exists():
            raise FileNotFoundError(
                f"Data tangkapan tidak ditemukan: {meta_path}. Jalankan 'run' terlebih dahulu."
            )
        raw: dict[str, Any] = json.loads(meta_path.read_text(encoding="utf-8"))
        valid_fields = set(CapturedStep.__dataclass_fields__.keys())
        steps = [
            CapturedStep(**{k: v for k, v in st.items() if k in valid_fields})
            for st in raw.get("steps", [])
        ]
        results.append(ModuleResult(module=mod, steps=steps))
    return results
