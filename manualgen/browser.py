"""Playwright execution engine for capturing manual book steps."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from .config import AppConfig, ModuleConfig, StepConfig
from .logger import ManualLogger, redact


class ReadOnlyBlockedError(RuntimeError):
    """Raised when an action or network write is blocked by safety.read_only."""


class RiskyActionBlockedError(RuntimeError):
    """Raised when an action matches safety.risky_keywords."""

    def __init__(self, matched_label: str, keyword: str) -> None:
        self.matched_label = matched_label
        self.keyword = keyword
        super().__init__(
            f"Aksi berisiko terdeteksi ('{matched_label}' cocok dengan '{keyword}')."
        )


class SessionExpiredError(RuntimeError):
    """Raised when the browser is unexpectedly redirected to the login page."""


@dataclass
class CapturedStep:
    number: int
    workflow_name: str
    title: str
    description: str
    screenshot_rel: str | None = None
    note: str = ""
    note_type: str = "tip"
    skipped: bool = False
    skip_reason: str = ""
    risky_stopped: bool = False
    reviewed: bool = False
    loading_detected: bool = False
    selector: str = ""
    selector_failed: bool = False


@dataclass
class ModuleResult:
    module: ModuleConfig
    steps: list[CapturedStep] = field(default_factory=list)
    skipped_steps: list[str] = field(default_factory=list)
    risky_stopped_steps: list[str] = field(default_factory=list)
    read_only_blocked: int = 0


def resolve_selector(raw: str) -> str:
    """Convert shorthand selector prefixes into Playwright selectors."""
    raw = raw.strip()
    if raw.startswith("testid:"):
        val = raw.split(":", 1)[1].strip()
        return f'[data-testid="{val}"]'
    if raw.startswith("id:"):
        val = raw.split(":", 1)[1].strip()
        return f"#{val}"
    if raw.startswith("name:"):
        val = raw.split(":", 1)[1].strip()
        return f'[name="{val}"]'
    if raw.startswith("button:"):
        val = raw.split(":", 1)[1].strip()
        pseudo_prefixes = (
            "has-text(",
            "text-is(",
            "text(",
            "has(",
            "not(",
            "is(",
            "where(",
            "nth-",
            "first-",
            "last-",
            "visible",
            "enabled",
            "disabled",
            "focus",
            "hover",
            "active",
        )
        if val.startswith(pseudo_prefixes):
            return raw
        escaped = val.replace('"', '\\"')
        return f'button:text-is("{escaped}")'
    return raw


def _locate(page: Any, raw_selector: str) -> Any:
    """Resolve selector (preferring visible matches over hidden responsive duplicates)."""
    raw = raw_selector.strip()
    if raw.startswith("iframe:") and ">>" in raw:
        frame_part, inner_part = raw[len("iframe:") :].split(">>", 1)
        frame_sel = resolve_selector(frame_part.strip())
        inner_sel = resolve_selector(inner_part.strip())
        base = page.frame_locator(frame_sel).locator(inner_sel)
    else:
        base = page.locator(resolve_selector(raw))
    try:
        vis = base.locator("visible=true")
        if vis.count() > 0:
            return vis.first
    except Exception:
        pass
    return base.first


def _fallback_selectors(raw_selector: str, step_title: str = "") -> list[str]:
    """Generate safe fallback selectors when a primary selector fails (e.g. icon-prefixed text)."""
    import re

    fallbacks: list[str] = []
    seen: set[str] = {raw_selector.strip()}

    def _add(sel: str) -> None:
        s = sel.strip()
        if s and s not in seen:
            seen.add(s)
            fallbacks.append(s)

    # 1. Strip newline or lowercase icon-ligature prefix inside has-text("...") / text-is("...")
    m = re.search(r'(has-text|text-is)\("([^"]+)"\)', raw_selector)
    if m:
        kind, inner = m.group(1), m.group(2)
        if "\n" in inner:
            parts = [p.strip() for p in inner.splitlines() if p.strip()]
            if len(parts) > 1:
                _add(raw_selector.replace(f'{kind}("{inner}")', f'has-text("{parts[-1]}")'))
        tokens = inner.split()
        if len(tokens) >= 2 and re.match(r"^[a-z][a-z0-9_]*$", tokens[0]):
            cleaned = " ".join(tokens[1:])
            _add(raw_selector.replace(f'{kind}("{inner}")', f'has-text("{cleaned}")'))

    # 2. Extract bold UI label from step title, e.g. "Klik menu **MCP** di sidebar"
    for bold in re.findall(r"\*\*([^*]{2,40})\*\*", step_title or ""):
        label = bold.strip().replace('"', '\\"')
        if label:
            _add(f'button:has-text("{label}")')
            _add(f'a:has-text("{label}")')

    return fallbacks


def _locate_with_fallback(page: Any, raw_selector: str, step_title: str = "") -> Any:
    """Return primary locator if present, otherwise first matching fallback locator."""
    primary = _locate(page, raw_selector)
    try:
        if primary.count() > 0:
            return primary
    except Exception:
        pass
    for cand in _fallback_selectors(raw_selector, step_title):
        loc = _locate(page, cand)
        try:
            if loc.count() > 0:
                return loc
        except Exception:
            continue
    return primary


def sanitize_generated_plan(
    plan: dict[str, Any],
    module_label: str,
    click_selector: str | None = None,
    base_url: str = "",
) -> dict[str, Any]:
    """Deterministically clean LLM-generated module plans so navigation & selectors don't break."""
    import re

    workflows = plan.get("workflows")
    if not isinstance(workflows, list) or not workflows:
        return plan

    def _clean_selector(sel: str) -> str:
        if not sel:
            return sel
        s = sel.strip()
        m = re.search(r'(has-text|text-is)\("([^"]+)"\)', s)
        if m:
            kind, inner = m.group(1), m.group(2)
            if "\n" in inner:
                parts = [p.strip() for p in inner.splitlines() if p.strip()]
                if parts:
                    s = s.replace(f'{kind}("{inner}")', f'has-text("{parts[-1]}")')
                    inner = parts[-1]
            tokens = inner.split()
            if len(tokens) >= 2 and re.match(r"^[a-z][a-z0-9_]*$", tokens[0]):
                cleaned = " ".join(tokens[1:])
                s = s.replace(f'{kind}("{inner}")', f'has-text("{cleaned}")')
        return s

    for wf in workflows:
        steps = wf.get("steps")
        if not isinstance(steps, list):
            continue
        for st in steps:
            if isinstance(st, dict) and isinstance(st.get("selector"), str):
                st["selector"] = _clean_selector(st["selector"])

    # For SPA button-navigated modules, strip conflicting leading goto / or broken sidebar clicks
    if click_selector:
        first_steps = workflows[0].get("steps")
        if isinstance(first_steps, list):
            lbl_low = module_label.lower()
            base_norm = base_url.rstrip("/")
            cleaned_head: list[dict[str, Any]] = []
            for idx, st in enumerate(first_steps):
                if idx < 2 and isinstance(st, dict):
                    act = str(st.get("action", "")).lower()
                    val = str(st.get("value", "")).strip().rstrip("/")
                    title_low = str(st.get("title", "")).lower()
                    sel_low = str(st.get("selector", "")).lower()
                    # Drop redundant leading goto to root (breaks SPA state)
                    if act == "goto" and val in {"", "/", base_norm}:
                        continue
                    # Drop LLM-guessed sidebar click for the same module (replaced by proven selector)
                    if act == "click" and (
                        lbl_low in title_low or lbl_low in sel_low
                    ) and st.get("selector") != click_selector:
                        continue
                cleaned_head.append(st)

            has_proven = any(
                isinstance(st, dict) and st.get("selector") == click_selector
                for st in cleaned_head[:2]
            )
            if not has_proven:
                cleaned_head.insert(
                    0,
                    {
                        "action": "click",
                        "value": "",
                        "title": f"Akses menu **{module_label}**",
                        "description": f"Pilih menu **{module_label}** pada bilah navigasi kiri. Sistem menampilkan halaman {module_label}.",
                        "selector": click_selector,
                        "note": "",
                        "note_type": "tip",
                    },
                )
            workflows[0]["steps"] = cleaned_head

    return plan


def _is_allowed_url(url: str, allowed_domains: str | list[str]) -> bool:
    parsed = urlparse(url)
    if parsed.scheme in {"data", "blob", "about"}:
        return True
    if not parsed.netloc:
        return True  # relative path
    if isinstance(allowed_domains, str):
        domains = [allowed_domains]
    else:
        domains = list(allowed_domains)
    return parsed.netloc in domains


def _install_context_guards(
    context: Any,
    app: AppConfig,
    logger: ManualLogger,
    extra_domains: list[str] | None = None,
    allow_write: bool = False,
    allow_write_paths: list[str] | None = None,
    read_only_flag_ref: dict[str, bool] | None = None,
    force_block_writes_ref: dict[str, bool] | None = None,
) -> None:
    """Enforce allowed_domains and read_only / open_confirm network blocking on a Playwright context."""
    allowed = list(app.allowed_domains)
    if extra_domains:
        for d in extra_domains:
            if d and d not in allowed:
                allowed.append(d)

    logged_blocked_domains: set[str] = set()
    write_paths = [p for p in (allow_write_paths or []) if p]

    def _guard_route(route: Any) -> None:
        req = route.request
        url = req.url
        parsed = urlparse(url)
        res_type = getattr(req, "resource_type", "")
        if not _is_allowed_url(url, allowed):
            if res_type in {"font", "stylesheet", "image"}:
                route.continue_()
                return
            dom = parsed.netloc or url
            if dom not in logged_blocked_domains:
                logged_blocked_domains.add(dom)
                logger.log_event("WARN", f"Domain luar diblokir: {dom}")
            route.abort()
            return

        method = (req.method or "GET").upper()
        temp_block = bool(force_block_writes_ref and force_block_writes_ref.get("active"))
        if method in {"POST", "PUT", "PATCH", "DELETE"} and (
            temp_block or (not allow_write and app.safety.read_only)
        ):
            path_allowed = (not temp_block) and any(
                parsed.path.startswith(wp) for wp in write_paths
            )
            if not path_allowed:
                if temp_block:
                    logger.log_event(
                        "INFO",
                        f"Request mutasi {method} {redact(parsed.path)} ditahan aman (mode pratinjau konfirmasi/eksplorasi).",
                    )
                else:
                    if read_only_flag_ref is not None:
                        read_only_flag_ref["blocked"] = True
                    logger.log_event(
                        "SKIP",
                        f"Request {method} {redact(parsed.path)} diblokir: read_only",
                    )
                route.abort()
                return

        route.continue_()

    context.route("**/*", _guard_route)


def _attach_page_handlers(
    page: Any,
    app: AppConfig,
    logger: ManualLogger,
    force_dismiss_dialogs_ref: dict[str, bool] | None = None,
) -> None:
    """Handle JS dialogs and downloads safely."""
    def _on_dialog(dialog: Any) -> None:
        msg = redact(dialog.message or "")
        logger.log_event("INFO", f"Dialog ({dialog.type}): {msg}")
        if (
            force_dismiss_dialogs_ref and force_dismiss_dialogs_ref.get("active")
        ) or app.safety.dialog_action == "dismiss":
            dialog.dismiss()
        else:
            dialog.accept()

    def _on_download(download: Any) -> None:
        dl_dir = (app.output_dir / "downloads").resolve()
        dl_dir.mkdir(parents=True, exist_ok=True)
        safe_name = Path(download.suggested_filename or "file.bin").name
        dest = (dl_dir / safe_name).resolve()
        try:
            dest.relative_to(dl_dir)
            download.save_as(str(dest))
            logger.log_event("INFO", f"Download disimpan aman di {dest}")
        except Exception as exc:
            logger.log_event("WARN", f"Download dibatalkan: {exc}")
            try:
                download.cancel()
            except Exception:
                pass

    page.on("dialog", _on_dialog)
    page.on("download", _on_download)


def _dismiss_overlays(page: Any, app: AppConfig) -> None:
    """Click or hide configured cookie/banner overlays."""
    for sel in app.safety.dismiss_selectors:
        try:
            loc = page.locator(resolve_selector(sel)).first
            if loc.count() > 0 and loc.is_visible():
                loc.click(timeout=2000)
                page.wait_for_timeout(150)
        except Exception:
            pass


def _scroll_container(page: Any, target: str = "bottom") -> None:
    """Scroll the actual scrollable container (main/overflow-y-auto div or window)."""
    page.evaluate(
        r"""(target) => {
            function findScrollContainer() {
                const candidates = Array.from(
                    document.querySelectorAll('main, [role="main"], div, section')
                ).filter(el => {
                    const st = getComputedStyle(el);
                    const oy = st.overflowY;
                    return (
                        (oy === 'auto' || oy === 'scroll') &&
                        el.scrollHeight > el.clientHeight + 20 &&
                        el.clientWidth > 200 &&
                        el.clientHeight > 200
                    );
                });
                candidates.sort((a, b) => (b.clientWidth * b.clientHeight) - (a.clientWidth * a.clientHeight));
                return candidates[0] || document.scrollingElement || document.documentElement;
            }
            const scroller = findScrollContainer();
            if (!scroller) return;
            const maxScroll = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
            const t = String(target || 'bottom').toLowerCase().trim();
            if (t === 'top') {
                scroller.scrollTop = 0;
            } else if (t === 'down') {
                scroller.scrollTop = Math.min(maxScroll, scroller.scrollTop + 600);
            } else if (t === 'up') {
                scroller.scrollTop = Math.max(0, scroller.scrollTop - 600);
            } else if (/^\d+$/.test(t)) {
                scroller.scrollTop = Math.min(maxScroll, parseInt(t, 10));
            } else {
                scroller.scrollTop = maxScroll;
            }
        }""",
        target,
    )


def _scroll_for_lazy_load(page: Any) -> None:
    """Incrementally scroll down and back up on the active scroll container to trigger lazy-loaded content."""
    try:
        page.evaluate(
            r"""async () => {
                const candidates = Array.from(
                    document.querySelectorAll('main, [role="main"], div, section')
                ).filter(el => {
                    const st = getComputedStyle(el);
                    const oy = st.overflowY;
                    return (
                        (oy === 'auto' || oy === 'scroll') &&
                        el.scrollHeight > el.clientHeight + 20 &&
                        el.clientWidth > 200 &&
                        el.clientHeight > 200
                    );
                });
                candidates.sort((a, b) => (b.clientWidth * b.clientHeight) - (a.clientWidth * a.clientHeight));
                const scroller = candidates[0] || document.scrollingElement || document.documentElement;
                const h = Math.min(scroller.scrollHeight || 0, 4000);
                for (let y = 0; y <= h; y += 600) {
                    scroller.scrollTop = y;
                    await new Promise(r => setTimeout(r, 80));
                }
                scroller.scrollTop = 0;
            }"""
        )
    except Exception:
        pass


def _wait_page_ready(page: Any, app: AppConfig) -> bool:
    """Wait for networkidle and spinners. Returns True if loading indicators remain visible."""
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        try:
            page.wait_for_load_state("load", timeout=10000)
        except Exception:
            pass

    loading_still_visible = False
    for sel in app.safety.spinner_selectors:
        try:
            locator = page.locator(sel)
            if locator.count() > 0:
                try:
                    locator.first.wait_for(state="hidden", timeout=8000)
                except Exception:
                    if locator.first.is_visible():
                        loading_still_visible = True
        except Exception:
            pass

    _dismiss_overlays(page, app)
    page.wait_for_timeout(250)
    return loading_still_visible


def _apply_pii_mask(page: Any, mask_selectors: list[str], auto_mask: bool = True) -> None:
    try:
        page.evaluate(
            r"""({selectors, autoMask}) => {
                const rules = selectors.map(s => `${s} { filter: blur(8px) !important; }`);
                rules.push('[data-manualgen-autoblur="1"] { filter: blur(7px) !important; }');
                const style = document.createElement('style');
                style.id = '__manualgen_pii_mask__';
                style.textContent = rules.join('\n');
                document.head.appendChild(style);

                if (autoMask) {
                    const emailRe = /\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/;
                    const phoneRe = /(?:\+62|08)\d[\d\s-]{7,13}\b/;
                    const tokenRe = /\b(?:eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}|sk-[A-Za-z0-9]{16,})\b/;
                    const nodes = document.querySelectorAll('span, td, p, div, a, li, code, small');
                    for (const el of nodes) {
                        if (el.children.length > 0) continue;
                        const txt = (el.textContent || '').trim();
                        if (!txt || txt.length > 120) continue;
                        if (emailRe.test(txt) || phoneRe.test(txt) || tokenRe.test(txt)) {
                            el.setAttribute('data-manualgen-autoblur', '1');
                        }
                    }
                }
            }""",
            {"selectors": mask_selectors or [], "autoMask": auto_mask},
        )
    except Exception:
        pass


def _remove_pii_mask(page: Any) -> None:
    try:
        page.evaluate(
            r"""() => {
                const el = document.getElementById('__manualgen_pii_mask__');
                if (el) el.remove();
                document.querySelectorAll('[data-manualgen-autoblur="1"]').forEach(n => {
                    n.removeAttribute('data-manualgen-autoblur');
                });
            }"""
        )
    except Exception:
        pass


def _has_open_modal(page: Any) -> bool:
    """Detect both ARIA dialogs and custom full-screen fixed modal backdrops (e.g. Tailwind fixed inset-0 z-50)."""
    try:
        return bool(
            page.evaluate(
                r"""() => {
                    const aria = document.querySelectorAll('[role="dialog"], [aria-modal="true"], .modal.show');
                    for (const el of aria) {
                        const r = el.getBoundingClientRect();
                        if (r.width > 50 && r.height > 50 && getComputedStyle(el).visibility !== 'hidden') return true;
                    }
                    const vw = window.innerWidth || 1366;
                    const vh = window.innerHeight || 768;
                    for (const el of document.querySelectorAll('div, section, dialog')) {
                        if (el.id && el.id.startsWith('__manualgen_')) continue;
                        const st = getComputedStyle(el);
                        if (st.position !== 'fixed' || st.pointerEvents === 'none' || st.visibility === 'hidden' || st.display === 'none') continue;
                        const z = parseInt(st.zIndex || '0', 10);
                        if (isNaN(z) || z < 20) continue;
                        const r = el.getBoundingClientRect();
                        if (r.width >= vw * 0.75 && r.height >= vh * 0.75) return true;
                    }
                    return false;
                }"""
            )
        )
    except Exception:
        return False


def _close_open_modals(page: Any) -> None:
    """Dismiss lingering ARIA or custom Tailwind modals via Escape, close button, or backdrop click."""
    try:
        if not _has_open_modal(page):
            return
        # 1. Try Escape key
        page.keyboard.press("Escape")
        page.wait_for_timeout(180)
        if not _has_open_modal(page):
            return

        # 2. Try clicking an explicit Close / Tutup / Batal / X button inside the modal overlay
        closed_by_btn = page.evaluate(
            r"""() => {
                const closeRe = /^(tutup|close|batal|cancel|keluar modal|x|×|✕|close_fullscreen)$/i;
                const buttons = Array.from(document.querySelectorAll('button, [role="button"]'));
                for (const btn of buttons.reverse()) {
                    const r = btn.getBoundingClientRect();
                    if (r.width === 0 || r.height === 0) continue;
                    const aria = (btn.getAttribute('aria-label') || '').trim();
                    const txt = (btn.innerText || btn.textContent || '').trim();
                    if (
                        /close|tutup/i.test(aria) ||
                        closeRe.test(txt)
                    ) {
                        const inFixed = !!btn.closest('[role="dialog"], [aria-modal="true"], .fixed');
                        if (inFixed) {
                            btn.click();
                            return true;
                        }
                    }
                }
                return false;
            }"""
        )
        if closed_by_btn:
            page.wait_for_timeout(180)
            if not _has_open_modal(page):
                return

        # 3. Try clicking top-left backdrop corner
        page.mouse.click(8, 8)
        page.wait_for_timeout(180)
    except Exception:
        pass


def _inject_highlights(page: Any, selectors: list[str], color: str) -> None:
    """Draw numbered highlight boxes around target elements using Playwright locators."""
    boxes: list[dict[str, float]] = []
    for raw_sel in selectors:
        if not raw_sel or raw_sel.startswith("iframe:"):
            continue
        try:
            loc = _locate(page, raw_sel)
            loc.scroll_into_view_if_needed(timeout=3000)
            box = loc.bounding_box(timeout=3000)
            if box and box["width"] > 0 and box["height"] > 0:
                boxes.append(box)
        except Exception:
            continue

    if not boxes:
        return

    page.evaluate(
        """({boxes, color}) => {
            const container = document.createElement('div');
            container.id = '__manualgen_highlights__';
            container.style.position = 'fixed';
            container.style.inset = '0';
            container.style.pointerEvents = 'none';
            container.style.zIndex = '2147483647';
            document.body.appendChild(container);

            boxes.forEach((rect, idx) => {
                const box = document.createElement('div');
                box.style.position = 'fixed';
                box.style.left = `${Math.max(0, rect.x - 4)}px`;
                box.style.top = `${Math.max(0, rect.y - 4)}px`;
                box.style.width = `${rect.width + 8}px`;
                box.style.height = `${rect.height + 8}px`;
                box.style.border = `3px solid ${color}`;
                box.style.borderRadius = '6px';
                box.style.boxShadow = '0 0 0 2px rgba(255,255,255,0.85)';

                const badge = document.createElement('span');
                badge.textContent = String(idx + 1);
                badge.style.position = 'absolute';
                badge.style.top = '-12px';
                badge.style.left = '-12px';
                badge.style.background = color;
                badge.style.color = '#ffffff';
                badge.style.fontFamily = 'sans-serif';
                badge.style.fontSize = '12px';
                badge.style.fontWeight = '700';
                badge.style.width = '22px';
                badge.style.height = '22px';
                badge.style.lineHeight = '22px';
                badge.style.textAlign = 'center';
                badge.style.borderRadius = '9999px';
                box.appendChild(badge);
                container.appendChild(box);
            });
        }""",
        {"boxes": boxes, "color": color},
    )


def _remove_highlights(page: Any) -> None:
    try:
        page.evaluate(
            """() => {
                const el = document.getElementById('__manualgen_highlights__');
                if (el) el.remove();
            }"""
        )
    except Exception:
        pass


def _show_live_banner(page: Any, text: str) -> None:
    """Show a non-intrusive live status badge in headed mode."""
    try:
        page.evaluate(
            """(msg) => {
                let box = document.getElementById('__manualgen_live_banner__');
                if (!box) {
                    box = document.createElement('div');
                    box.id = '__manualgen_live_banner__';
                    box.style.position = 'fixed';
                    box.style.bottom = '16px';
                    box.style.right = '16px';
                    box.style.background = 'rgba(15, 23, 42, 0.9)';
                    box.style.color = '#f8fafc';
                    box.style.padding = '8px 14px';
                    box.style.borderRadius = '9999px';
                    box.style.fontFamily = 'sans-serif';
                    box.style.fontSize = '13px';
                    box.style.fontWeight = '600';
                    box.style.zIndex = '2147483646';
                    box.style.boxShadow = '0 4px 12px rgba(0,0,0,0.25)';
                    box.style.pointerEvents = 'none';
                    document.body.appendChild(box);
                }
                box.textContent = msg;
            }""",
            text,
        )
    except Exception:
        pass


def _hide_live_banner(page: Any) -> None:
    try:
        page.evaluate(
            """() => {
                const el = document.getElementById('__manualgen_live_banner__');
                if (el) el.remove();
            }"""
        )
    except Exception:
        pass


def _take_clean_screenshot(
    page: Any,
    app: AppConfig,
    dest: Path,
    highlight_selectors: list[str] | None = None,
) -> bool:
    """Wait for page ready, apply PII mask & highlights, capture, and return loading_detected."""
    loading_detected = _wait_page_ready(page, app)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _hide_live_banner(page)
    _apply_pii_mask(page, app.safety.mask_selectors)
    if highlight_selectors:
        _inject_highlights(page, highlight_selectors, "#ef4444")
    try:
        page.screenshot(path=str(dest), full_page=False)
    finally:
        _remove_highlights(page)
        _remove_pii_mask(page)
    return loading_detected


def _check_risky_element(
    page: Any,
    app: AppConfig,
    step: StepConfig,
) -> tuple[bool, str, str]:
    """Deterministically inspect target element attributes/text against safety.risky_keywords."""
    if step.allow_risky and app.environment != "produksi":
        return False, "", ""

    keywords = [k.lower() for k in app.safety.risky_keywords if k]
    if not keywords:
        return False, "", ""

    texts_to_check: list[str] = []
    display_label = step.title or step.selector
    if step.selector:
        try:
            loc = _locate(page, step.selector)
            if loc.count() > 0:
                info = loc.evaluate(
                    """(el) => ({
                        text: (el.innerText || el.textContent || '').trim(),
                        aria: el.getAttribute('aria-label') || '',
                        title: el.getAttribute('title') || '',
                        value: el.getAttribute('value') || '',
                        name: el.getAttribute('name') || '',
                        id: el.id || '',
                        type: el.getAttribute('type') || ''
                    })"""
                )
                for k in ("text", "aria", "title", "value", "name", "id"):
                    if info.get(k):
                        texts_to_check.append(str(info[k]))
                if info.get("text"):
                    display_label = str(info["text"])[:60]
                elif info.get("aria"):
                    display_label = str(info["aria"])[:60]
                elif info.get("value"):
                    display_label = str(info["value"])[:60]
        except Exception:
            pass

    texts_to_check.extend([step.title or "", step.selector or "", step.value or ""])
    combined = " ".join(texts_to_check).lower()
    for kw in keywords:
        if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", combined):
            return True, display_label, kw
    return False, "", ""


def _substitute_demo_vars(text: str, run_id: str, demo_prefix: str) -> str:
    if not text:
        return text
    return text.replace("${run_id}", run_id).replace("${demo_prefix}", demo_prefix)


def _looks_like_login_redirect(page: Any, app: AppConfig) -> bool:
    """Detect if session expired and browser was redirected back to login page."""
    if not app.auth.username and not app.auth.login_url:
        return False
    cur_url = (page.url or "").lower()
    if app.auth.login_url and urlparse(app.auth.login_url).path:
        login_path = urlparse(app.auth.login_url).path.lower().rstrip("/")
        if login_path and login_path in cur_url:
            return True
    try:
        pw_count = page.locator("input[type='password']").count()
        if pw_count > 0 and ("login" in cur_url or "signin" in cur_url or "masuk" in cur_url):
            return True
    except Exception:
        pass
    return False


def ensure_login(browser: Any, app: AppConfig, logger: ManualLogger) -> Path | None:
    """Log in once and persist storage_state outside output_dir. Retries at most once."""
    if not app.auth.username and not app.auth.password_env:
        return None

    state_path = app.storage_state_path
    state_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(state_path.parent, 0o700)
    except OSError:
        pass

    login_url = app.auth.login_url or app.base_url
    allowed_login_domains = list(app.allowed_domains) + list(app.auth.sso_domains)
    if not _is_allowed_url(login_url, allowed_login_domains):
        raise RuntimeError(f"Login URL di luar domain yang diizinkan: {login_url}")

    password = app.auth.resolve_password()
    if password:
        logger.add_secret(password)
    last_error: Exception | None = None

    for attempt in (1, 2):
        context = browser.new_context(
            viewport={"width": app.viewport_width, "height": app.viewport_height},
            locale=app.locale,
        )
        _install_context_guards(
            context,
            app,
            logger,
            extra_domains=app.auth.sso_domains,
            allow_write=True,
            allow_write_paths=app.auth.allow_write_paths,
        )
        page = context.new_page()
        _attach_page_handlers(page, app, logger)
        try:
            print(f"[Login] Membuka {redact(login_url)} (percobaan {attempt}/2)...", flush=True)
            page.goto(login_url, wait_until="domcontentloaded", timeout=20000)
            _wait_page_ready(page, app)
            _show_live_banner(page, f"AI: Mengisi login ({app.auth.username})...")
            page.locator(resolve_selector(app.auth.username_selector)).first.fill(
                app.auth.username, timeout=10000
            )
            page.locator(resolve_selector(app.auth.password_selector)).first.fill(
                password, timeout=10000
            )
            _show_live_banner(page, "AI: Mengirim form login...")
            page.locator(resolve_selector(app.auth.submit_selector)).first.click(
                timeout=10000
            )
            _wait_page_ready(page, app)

            if app.auth.success_selector:
                page.locator(resolve_selector(app.auth.success_selector)).first.wait_for(
                    state="visible", timeout=15000
                )

            context.storage_state(path=str(state_path))
            try:
                os.chmod(state_path, 0o600)
            except OSError:
                pass
            print("[Login] Berhasil.", flush=True)
            logger.log_event("INFO", f"Login berhasil pada percobaan ke-{attempt}.")
            context.close()
            return state_path
        except Exception as exc:
            last_error = exc
            try:
                inputs = page.evaluate(
                    """() => Array.from(document.querySelectorAll('input, button')).map(el => ({
                        tag: el.tagName.toLowerCase(),
                        type: el.getAttribute('type') || '',
                        name: el.getAttribute('name') || '',
                        id: el.id || '',
                        placeholder: el.getAttribute('placeholder') || '',
                        text: (el.innerText || '').trim().slice(0, 40)
                    })).slice(0, 15)"""
                )
                print(
                    f"[Login] Gagal (percobaan {attempt}/2). URL saat ini: {redact(page.url, [password])}",
                    flush=True,
                )
                print(f"[Login] Elemen yang terlihat di halaman: {inputs}", flush=True)
            except Exception:
                pass
            logger.log_event(
                "WARN",
                f"Login gagal (percobaan {attempt}/2): {redact(str(exc), [password])}",
            )
            context.close()

    raise RuntimeError(
        f"Login gagal dua kali, proses dihentikan: {redact(str(last_error), [password])}. "
        f"Jika aplikasi memakai OTP/CAPTCHA/2FA, jalankan 'manualgen.py login <target> --manual'."
    )


def manual_login(app: AppConfig, logger: ManualLogger) -> Path:
    """Open headed Chromium so user can complete OTP/CAPTCHA/2FA login manually."""
    from playwright.sync_api import sync_playwright

    state_path = app.storage_state_path
    state_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(state_path.parent, 0o700)
    except OSError:
        pass

    login_url = app.auth.login_url or app.base_url
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(
            viewport={"width": app.viewport_width, "height": app.viewport_height},
            locale=app.locale,
        )
        _install_context_guards(
            context,
            app,
            logger,
            extra_domains=app.auth.sso_domains,
            allow_write=True,
        )
        page = context.new_page()
        page.goto(login_url, wait_until="domcontentloaded", timeout=30000)
        print(
            "\n[Login Manual] Silakan selesaikan login (termasuk OTP/CAPTCHA/2FA) di jendela browser.\n"
            "Setelah berhasil masuk, tekan ENTER di terminal ini untuk menyimpan sesi..."
        )
        input()
        context.storage_state(path=str(state_path))
        try:
            os.chmod(state_path, 0o600)
        except OSError:
            pass
        logger.log_event("INFO", f"Login manual selesai. State disimpan ke {state_path}.")
        context.close()
        browser.close()
    return state_path


def _execute_single_step(
    page: Any,
    app: AppConfig,
    step: StepConfig,
    shot_path: Path | None,
    run_id: str = "",
    demo_prefix: str = "DEMO",
    read_only_flag_ref: dict[str, bool] | None = None,
    force_block_writes_ref: dict[str, bool] | None = None,
    force_dismiss_dialogs_ref: dict[str, bool] | None = None,
) -> bool:
    """Execute one step. Returns loading_detected flag."""
    action = step.action
    loading_detected = False

    if action == "goto":
        raw_val = _substitute_demo_vars(step.value, run_id, demo_prefix)
        target = urljoin(app.base_url + "/", raw_val.lstrip("/"))
        if not _is_allowed_url(target, app.allowed_domains):
            raise RuntimeError(f"Navigasi diblokir ke domain luar: {target}")
        page.goto(target, wait_until="domcontentloaded", timeout=20000)
        _scroll_for_lazy_load(page)
        if step.screenshot and shot_path:
            hl = [step.selector] if (step.highlight and step.selector) else []
            loading_detected = _take_clean_screenshot(page, app, shot_path, hl)
        return loading_detected

    if action in {"wait", "wait_for"}:
        if step.selector:
            _locate_with_fallback(page, step.selector, step.title).wait_for(
                state="visible", timeout=15000
            )
        else:
            page.wait_for_timeout(int(step.value or 1000))
        if step.screenshot and shot_path:
            hl = [step.selector] if (step.highlight and step.selector) else []
            loading_detected = _take_clean_screenshot(page, app, shot_path, hl)
        return loading_detected

    if action == "scroll_to":
        if step.selector:
            loc = _locate_with_fallback(page, step.selector, step.title)
            try:
                loc.scroll_into_view_if_needed(timeout=10000)
                loc.evaluate(
                    "el => el.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'})"
                )
            except Exception:
                _scroll_container(page, step.value or "bottom")
        else:
            _scroll_container(page, step.value or "bottom")
        page.wait_for_timeout(250)
        if step.screenshot and shot_path:
            hl = [step.selector] if (step.highlight and step.selector) else []
            loading_detected = _take_clean_screenshot(page, app, shot_path, hl)
        return loading_detected

    if action == "hover":
        if step.selector:
            loc = _locate_with_fallback(page, step.selector, step.title)
            loc.scroll_into_view_if_needed(timeout=10000)
            loc.hover(timeout=10000)
        if step.screenshot and shot_path:
            hl = [step.selector] if (step.highlight and step.selector) else []
            loading_detected = _take_clean_screenshot(page, app, shot_path, hl)
        return loading_detected

    if action == "note_only" or step.risky_stop:
        if step.screenshot and shot_path:
            hl = [step.selector] if (step.highlight and step.selector) else []
            loading_detected = _take_clean_screenshot(page, app, shot_path, hl)
        return loading_detected

    if action == "open_confirm":
        # Safely click a Save/Update/Delete trigger up to its confirmation modal while blocking actual HTTP mutations
        if force_block_writes_ref is not None:
            force_block_writes_ref["active"] = True
        if force_dismiss_dialogs_ref is not None:
            force_dismiss_dialogs_ref["active"] = True
        try:
            had_modal_before = _has_open_modal(page)
            if step.selector:
                loc = _locate_with_fallback(page, step.selector, step.title)
                loc.scroll_into_view_if_needed(timeout=10000)
                try:
                    loc.click(timeout=8000)
                except Exception:
                    pass
                page.wait_for_timeout(450)

            has_modal_now = _has_open_modal(page)
            if step.screenshot and shot_path:
                confirm_hl: list[str] = []
                if step.highlight:
                    if has_modal_now:
                        # Highlight the final confirm button inside the modal if visible
                        modal_confirm_sel = page.evaluate(
                            r"""() => {
                                const re = /^(ya|hapus|delete|konfirmasi|confirm|simpan|perbarui|lanjutkan|ok|yes)\b/i;
                                const btns = Array.from(document.querySelectorAll('[role="dialog"] button, [aria-modal="true"] button, .fixed button'));
                                for (const b of btns.reverse()) {
                                    const r = b.getBoundingClientRect();
                                    if (r.width === 0 || r.height === 0) continue;
                                    const txt = (b.innerText || b.textContent || '').replace(/\s+/g, ' ').trim();
                                    if (txt && re.test(txt) && !/batal|cancel|tutup/i.test(txt)) {
                                        return `button:has-text("${txt.slice(0, 40).replace(/"/g, '\\"')}")`;
                                    }
                                }
                                return '';
                            }"""
                        )
                        confirm_hl = [modal_confirm_sel] if modal_confirm_sel else ([step.selector] if step.selector else [])
                    elif step.selector:
                        confirm_hl = [step.selector]
                loading_detected = _take_clean_screenshot(page, app, shot_path, confirm_hl)

            # Always cancel/dismiss the confirmation modal afterwards so no real mutation happens
            if has_modal_now or not had_modal_before:
                _close_open_modals(page)
        finally:
            if force_block_writes_ref is not None:
                force_block_writes_ref["active"] = False
            if force_dismiss_dialogs_ref is not None:
                force_dismiss_dialogs_ref["active"] = False
        return loading_detected

    if action in {"click", "press", "setup"}:
        if action in {"click", "press"}:
            is_risky, matched_label, kw = _check_risky_element(page, app, step)
            if is_risky:
                if step.screenshot and shot_path:
                    hl = [step.selector] if (step.highlight and step.selector) else []
                    try:
                        _take_clean_screenshot(page, app, shot_path, hl)
                    except Exception:
                        pass
                raise RiskyActionBlockedError(matched_label, kw)

        if step.action == "click" and step.screenshot and shot_path:
            hl = [step.selector] if (step.highlight and step.selector) else []
            loading_detected = _take_clean_screenshot(page, app, shot_path, hl)

        if step.selector:
            loc = _locate_with_fallback(page, step.selector, step.title)
            loc.scroll_into_view_if_needed(timeout=10000)
            if action == "press":
                loc.press(step.value or "Enter", timeout=10000)
            else:
                loc.click(timeout=10000)
            _wait_page_ready(page, app)
        elif action == "press" and step.value:
            page.keyboard.press(step.value)
            _wait_page_ready(page, app)

        if read_only_flag_ref and read_only_flag_ref.get("blocked"):
            read_only_flag_ref["blocked"] = False
            raise ReadOnlyBlockedError("Request tulis diblokir oleh mode read_only.")
        return loading_detected

    if action in {"fill", "select", "check", "uncheck"}:
        if app.safety.read_only:
            raise ReadOnlyBlockedError(f"Mode baca-saja aktif: aksi {action} diblokir.")

        highlight_targets: list[str] = []
        if action == "fill":
            if step.fields:
                for field_item in step.fields:
                    val = _substitute_demo_vars(field_item.value, run_id, demo_prefix)
                    loc = _locate(page, field_item.selector)
                    loc.scroll_into_view_if_needed(timeout=10000)
                    loc.fill(val, timeout=10000)
                    highlight_targets.append(field_item.selector)
            elif step.selector:
                val = _substitute_demo_vars(step.value, run_id, demo_prefix)
                loc = _locate(page, step.selector)
                loc.scroll_into_view_if_needed(timeout=10000)
                loc.fill(val, timeout=10000)
                highlight_targets.append(step.selector)
        elif action == "select" and step.selector:
            val = _substitute_demo_vars(step.value, run_id, demo_prefix)
            loc = _locate(page, step.selector)
            loc.scroll_into_view_if_needed(timeout=10000)
            loc.select_option(val, timeout=10000)
            highlight_targets.append(step.selector)
        elif action in {"check", "uncheck"} and step.selector:
            loc = _locate(page, step.selector)
            loc.scroll_into_view_if_needed(timeout=10000)
            if action == "check":
                loc.check(timeout=10000)
            else:
                loc.uncheck(timeout=10000)
            highlight_targets.append(step.selector)

        if step.screenshot and shot_path:
            hl = highlight_targets if step.highlight else []
            loading_detected = _take_clean_screenshot(page, app, shot_path, hl)
        return loading_detected

    return loading_detected


def run_modules(
    app: AppConfig,
    modules: list[ModuleConfig],
    logger: ManualLogger,
    headless: bool = True,
) -> list[ModuleResult]:
    """Run Playwright against all target modules and capture screenshots."""
    from playwright.sync_api import sync_playwright

    run_id = datetime.now().strftime("%H%M%S")
    demo_prefix = f"DEMO {run_id}"
    results: list[ModuleResult] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            slow_mo=350 if not headless else 0,
        )
        try:
            state_path = ensure_login(browser, app, logger)
            context_kwargs: dict[str, Any] = {
                "viewport": {"width": app.viewport_width, "height": app.viewport_height},
                "locale": app.locale,
                "accept_downloads": True,
            }
            if state_path and state_path.exists():
                context_kwargs["storage_state"] = str(state_path)

            context = browser.new_context(**context_kwargs)
            ro_flag = {"blocked": False}
            temp_block_writes = {"active": False}
            temp_dismiss_dialogs = {"active": False}
            _install_context_guards(
                context,
                app,
                logger,
                allow_write=False,
                read_only_flag_ref=ro_flag,
                force_block_writes_ref=temp_block_writes,
            )
            page = context.new_page()
            _attach_page_handlers(
                page, app, logger, force_dismiss_dialogs_ref=temp_dismiss_dialogs
            )

            def _on_popup(popup: Any) -> None:
                logger.log_event("INFO", f"Popup/tab baru terbuka: {redact(popup.url)}")
                _attach_page_handlers(
                    popup, app, logger, force_dismiss_dialogs_ref=temp_dismiss_dialogs
                )

            context.on("page", _on_popup)

            # Open base_url once so logged-in SPA shell & sidebar are loaded before step 1
            page.goto(app.base_url, wait_until="domcontentloaded", timeout=20000)
            _wait_page_ready(page, app)

            for mod in modules:
                _close_open_modals(page)
                if _has_open_modal(page):
                    page.goto(app.base_url, wait_until="domcontentloaded", timeout=20000)
                    _wait_page_ready(page, app)
                mod_dir = app.output_dir / mod.id
                shots_dir = mod_dir / "shots"
                shots_dir.mkdir(parents=True, exist_ok=True)
                mod_result = ModuleResult(module=mod)
                step_counter = 0

                try:
                    for st in mod.setup:
                        try:
                            _execute_single_step(
                                page, app, st, None, run_id, demo_prefix, ro_flag
                            )
                        except Exception as exc:
                            logger.log_event("WARN", f"[{mod.id}] Setup '{st.title}' gagal: {redact(str(exc))}")

                    for wf in mod.workflows:
                        _close_open_modals(page)
                        for step in wf.steps:
                            if step.action == "setup":
                                try:
                                    _execute_single_step(
                                        page, app, step, None, run_id, demo_prefix, ro_flag
                                    )
                                except Exception as exc:
                                    logger.log_event(
                                        "WARN",
                                        f"[{mod.id}] Setup '{step.title}' gagal: {redact(str(exc))}",
                                    )
                                continue

                            step_counter += 1
                            shot_name = f"{step_counter:02d}.png"
                            shot_path = shots_dir / shot_name if step.screenshot else None
                            shot_rel = f"shots/{shot_name}" if step.screenshot else None
                            print(
                                f"[{mod.id}] Langkah {step_counter}: {step.title} ({step.action})",
                                flush=True,
                            )
                            if not headless:
                                _show_live_banner(
                                    page, f"AI [{mod.title}] #{step_counter}: {step.title}"
                                )

                            if step.risky_stop or step.action == "note_only":
                                loading_flag = False
                                try:
                                    loading_flag = _execute_single_step(
                                        page, app, step, shot_path, run_id, demo_prefix, ro_flag
                                    )
                                except Exception:
                                    pass
                                logger.log_event(
                                    "RISKY_STOP",
                                    f"[{mod.id}] Langkah {step_counter} '{step.title}' tidak dieksekusi karena berisiko.",
                                )
                                mod_result.risky_stopped_steps.append(
                                    f"{mod.title} - {step.title}"
                                )
                                mod_result.steps.append(
                                    CapturedStep(
                                        number=step_counter,
                                        workflow_name=wf.name,
                                        title=step.title,
                                        description=step.description,
                                        screenshot_rel=shot_rel if (shot_path and shot_path.exists()) else None,
                                        note=step.note,
                                        note_type=step.note_type,
                                        risky_stopped=True,
                                        reviewed=step.reviewed,
                                        loading_detected=loading_flag,
                                        selector=step.selector,
                                    )
                                )
                                continue

                            succeeded = False
                            loading_flag = False
                            last_err: Exception | None = None
                            for attempt in (1, 2):
                                try:
                                    ro_flag["blocked"] = False
                                    loading_flag = _execute_single_step(
                                        page,
                                        app,
                                        step,
                                        shot_path,
                                        run_id,
                                        demo_prefix,
                                        ro_flag,
                                        temp_block_writes,
                                        temp_dismiss_dialogs,
                                    )
                                    succeeded = True
                                    break
                                except (RiskyActionBlockedError, ReadOnlyBlockedError) as exc:
                                    last_err = exc
                                    break
                                except Exception as exc:
                                    last_err = exc
                                    if attempt == 1:
                                        page.wait_for_timeout(800)

                            if isinstance(last_err, RiskyActionBlockedError):
                                label = last_err.matched_label or step.title
                                desc = f"Klik **{label}** untuk menyelesaikan (tidak dijalankan dalam panduan ini)."
                                logger.log_event(
                                    "RISKY_STOP",
                                    f"[{mod.id}] Langkah {step_counter} '{step.title}' diblokir denylist ({last_err.keyword}).",
                                )
                                mod_result.risky_stopped_steps.append(
                                    f"{mod.title} - {step.title}"
                                )
                                mod_result.steps.append(
                                    CapturedStep(
                                        number=step_counter,
                                        workflow_name=wf.name,
                                        title=step.title,
                                        description=desc,
                                        screenshot_rel=shot_rel if (shot_path and shot_path.exists()) else None,
                                        note=step.note,
                                        note_type="warning",
                                        risky_stopped=True,
                                        reviewed=step.reviewed,
                                        selector=step.selector,
                                    )
                                )
                                continue

                            if isinstance(last_err, ReadOnlyBlockedError):
                                mod_result.read_only_blocked += 1
                                logger.log_event(
                                    "SKIP",
                                    f"[{mod.id}] Langkah {step_counter} '{step.title}' skipped: read_only",
                                )
                                mod_result.skipped_steps.append(
                                    f"{mod.title} - {step.title}: skipped: read_only"
                                )
                                mod_result.steps.append(
                                    CapturedStep(
                                        number=step_counter,
                                        workflow_name=wf.name,
                                        title=step.title,
                                        description=step.description,
                                        screenshot_rel=None,
                                        note=step.note,
                                        note_type=step.note_type,
                                        skipped=True,
                                        skip_reason="read_only",
                                        reviewed=step.reviewed,
                                        selector=step.selector,
                                    )
                                )
                                continue

                            if succeeded and _looks_like_login_redirect(page, app):
                                logger.log_event(
                                    "ERROR",
                                    f"[{mod.id}] Sesi login kedaluwarsa (redirect ke login pada '{step.title}').",
                                )
                                raise SessionExpiredError(
                                    "Sesi login kedaluwarsa di tengah eksekusi (halaman dialihkan ke login). "
                                    "Silakan login ulang atau gunakan 'manualgen.py login <target> --manual'."
                                )

                            if not succeeded:
                                err_shot = shots_dir / f"error_{step_counter:02d}.png"
                                try:
                                    page.screenshot(path=str(err_shot))
                                except Exception:
                                    pass
                                logger.log_event(
                                    "SKIP",
                                    f"[{mod.id}] Langkah {step_counter} '{step.title}' dilewati: {redact(str(last_err))}",
                                )
                                mod_result.skipped_steps.append(
                                    f"{mod.title} - {step.title}: {redact(str(last_err))}"
                                )
                                mod_result.steps.append(
                                    CapturedStep(
                                        number=step_counter,
                                        workflow_name=wf.name,
                                        title=step.title,
                                        description=step.description,
                                        screenshot_rel=None,
                                        note=step.note,
                                        note_type=step.note_type,
                                        skipped=True,
                                        skip_reason="error",
                                        reviewed=step.reviewed,
                                        selector=step.selector,
                                        selector_failed=True,
                                    )
                                )
                            else:
                                mod_result.steps.append(
                                    CapturedStep(
                                        number=step_counter,
                                        workflow_name=wf.name,
                                        title=step.title,
                                        description=step.description,
                                        screenshot_rel=shot_rel,
                                        note=step.note,
                                        note_type=step.note_type,
                                        reviewed=step.reviewed,
                                        loading_detected=loading_flag,
                                        selector=step.selector,
                                    )
                                )
                finally:
                    for td in mod.teardown:
                        try:
                            _execute_single_step(
                                page, app, td, None, run_id, demo_prefix, ro_flag
                            )
                        except Exception as exc:
                            logger.log_event(
                                "WARN",
                                f"[{mod.id}] Teardown '{td.title}' gagal: {redact(str(exc))}",
                            )

                results.append(mod_result)
                meta_path = mod_dir / "captured.json"
                meta_path.write_text(
                    json.dumps(
                        {
                            "module_id": mod.id,
                            "title": mod.title,
                            "intro": mod.intro,
                            "target_role": mod.target_role,
                            "prerequisites": mod.prerequisites,
                            "steps": [s.__dict__ for s in mod_result.steps],
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
            context.close()
        finally:
            browser.close()

    return results


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "modul"


def _extract_page_elements(page: Any) -> list[dict[str, Any]]:
    """Extract visible interactive elements, form labels/options, icon action buttons, and headings."""
    return page.evaluate(
        r"""() => {
            function cleanText(el) {
                const clone = el.cloneNode(true);
                clone.querySelectorAll(
                    '.material-symbols-outlined, .material-symbols-rounded, .material-symbols-sharp, .material-icons, svg, [aria-hidden="true"]'
                ).forEach(n => n.remove());
                return (clone.textContent || '').replace(/\s+/g, ' ').trim();
            }
            function detectIconAction(el) {
                const iconNode = el.querySelector('.material-symbols-outlined, .material-symbols-rounded, .material-symbols-sharp, .material-icons');
                if (iconNode) {
                    const ic = (iconNode.textContent || '').trim().toLowerCase();
                    if (/^(edit|edit_note|border_color|draw)$/.test(ic)) return { label: 'Edit', iconText: ic };
                    if (/^(delete|delete_forever|delete_outline|trash)$/.test(ic)) return { label: 'Hapus', iconText: ic };
                    if (/^(add|add_circle)$/.test(ic)) return { label: 'Tambah', iconText: ic };
                }
                return null;
            }
            function findFieldLabel(el) {
                if (el.labels && el.labels.length > 0) {
                    return cleanText(el.labels[0]);
                }
                const parentLabel = el.closest('label');
                if (parentLabel) return cleanText(parentLabel);
                const prev = el.previousElementSibling;
                if (prev && prev.tagName.toLowerCase() === 'label') return cleanText(prev);
                const wrap = el.parentElement;
                if (wrap) {
                    const lbl = wrap.querySelector('label');
                    if (lbl) return cleanText(lbl);
                }
                return '';
            }
            const items = [];
            const nodes = document.querySelectorAll(
                'h1, h2, h3, nav a, button, a[href], input, select, textarea, [data-testid]'
            );
            for (const el of nodes) {
                const rect = el.getBoundingClientRect();
                if (rect.width === 0 && rect.height === 0) continue;
                const tag = el.tagName.toLowerCase();
                const isInput = (tag === 'input' || tag === 'textarea' || tag === 'select');
                const placeholder = el.getAttribute('placeholder') || '';
                const aria = el.getAttribute('aria-label') || '';
                const titleAttr = el.getAttribute('title') || '';
                const fieldLabel = isInput ? findFieldLabel(el) : '';
                const rawClean = isInput ? '' : cleanText(el);
                const iconAct = (!isInput && !rawClean && !aria && !titleAttr && tag === 'button') ? detectIconAction(el) : null;

                let text = isInput
                    ? (fieldLabel || placeholder || aria || titleAttr).trim().slice(0, 80)
                    : (rawClean || aria || titleAttr || (iconAct ? iconAct.label : '')).trim().slice(0, 80);
                if (!isInput && !text) continue;

                const testid = el.getAttribute('data-testid') || '';
                const id = el.id || '';
                const name = el.getAttribute('name') || '';
                let selector = tag;
                if (testid) selector = `testid:${testid}`;
                else if (id) selector = `id:${id}`;
                else if (name) selector = `name:${name}`;
                else if (aria) selector = `${tag}[aria-label="${aria.replace(/"/g, '\\"')}"]`;
                else if (titleAttr) selector = `${tag}[title="${titleAttr.replace(/"/g, '\\"')}"]`;
                else if (iconAct) selector = `button:has(:text-is("${iconAct.iconText}"))`;
                else if (isInput && placeholder) selector = `${tag}[placeholder="${placeholder.replace(/"/g, '\\"')}"]`;
                else if ((tag === 'button' || tag === 'a' || tag === 'h1' || tag === 'h2' || tag === 'h3') && text) {
                    const snippet = text.slice(0, 50).replace(/"/g, '\\"');
                    selector = `${tag}:has-text("${snippet}")`;
                }

                let options = [];
                if (tag === 'select') {
                    options = Array.from(el.querySelectorAll('option'))
                        .map(o => (o.value || o.textContent || '').trim())
                        .filter(Boolean)
                        .slice(0, 5);
                }

                items.push({
                    tag,
                    text,
                    label: fieldLabel,
                    placeholder,
                    options,
                    is_placeholder: isInput,
                    selector,
                    type: el.getAttribute('type') || ''
                });
            }
            return items;
        }"""
    )


def select_explore_targets(
    app: AppConfig,
    nav_links: list[dict[str, str]],
    override_modules: list[str] | None = None,
) -> list[dict[str, str]]:
    """Filter discovered navigation links based on scope config (all vs selected)."""
    same_origin = [
        item for item in nav_links if _is_allowed_url(item["href"], app.allowed_domains)
    ]

    def _is_excluded(item: dict[str, str]) -> bool:
        hay = f"{item.get('label', '')} {item.get('href', '')}".lower()
        return any(ex.lower() in hay for ex in app.scope.exclude if ex)

    candidates = [item for item in same_origin if not _is_excluded(item)]

    selected_list = override_modules if override_modules else (
        app.scope.modules if app.scope.mode == "selected" else []
    )
    if override_modules or app.scope.mode == "selected":
        matched: list[dict[str, str]] = []
        for target in selected_list:
            t_low = target.lower().strip()
            found = next(
                (
                    item
                    for item in candidates
                    if t_low in item.get("label", "").lower()
                    or t_low in item.get("href", "").lower()
                ),
                None,
            )
            if found:
                if found not in matched:
                    matched.append(found)
            elif target.startswith("/") or target.startswith("http"):
                direct_url = (
                    target
                    if target.startswith("http")
                    else urljoin(app.base_url + "/", target.lstrip("/"))
                )
                if _is_allowed_url(direct_url, app.allowed_domains):
                    matched.append({"href": direct_url, "label": target.strip("/") or "Beranda"})
        return matched

    return candidates[: app.scope.max_pages]


def _discover_sub_views(
    page: Any,
    app: AppConfig,
    max_subpages: int,
    headless: bool = True,
) -> list[dict[str, Any]]:
    """Safely explore in-page tabs, detail views, AND (when not read_only) Create/Edit forms & Delete confirmation modals."""
    if max_subpages <= 0:
        return []

    include_crud = not app.safety.read_only
    raw_triggers: list[dict[str, str]] = page.evaluate(
        r"""(includeCrud) => {
            function cleanText(el) {
                const clone = el.cloneNode(true);
                clone.querySelectorAll(
                    '.material-symbols-outlined, .material-symbols-rounded, .material-symbols-sharp, .material-icons, .fa, .fas, .far, .fab, .bi, svg, [aria-hidden="true"]'
                ).forEach(n => n.remove());
                return (clone.textContent || '').replace(/\s+/g, ' ').trim();
            }
            function detectIconAction(el) {
                const iconNode = el.querySelector('.material-symbols-outlined, .material-symbols-rounded, .material-symbols-sharp, .material-icons');
                if (iconNode) {
                    const ic = (iconNode.textContent || '').trim().toLowerCase();
                    if (/^(edit|edit_note|border_color|draw)$/.test(ic)) return { label: 'Edit', kind: 'edit_form', iconText: ic };
                    if (/^(delete|delete_forever|delete_outline|trash)$/.test(ic)) return { label: 'Hapus', kind: 'delete_confirm', iconText: ic };
                }
                return null;
            }
            const out = [];
            const seen = new Set();
            const seenKinds = { create_form: 0, edit_form: 0, delete_confirm: 0 };
            const root = document.querySelector('main, [role="main"]') || document.body;
            const nodes = root.querySelectorAll(
                '[role="tab"], [data-state][role="tab"], button, a[href]'
            );
            for (const el of nodes) {
                if (el.closest('aside, nav, [role="navigation"]')) continue;
                const rect = el.getBoundingClientRect();
                if (rect.width === 0 && rect.height === 0) continue;

                const aria = (el.getAttribute('aria-label') || '').trim();
                const titleAttr = (el.getAttribute('title') || '').trim();
                const rawClean = cleanText(el);
                const iconAct = (!rawClean && !aria && !titleAttr) ? detectIconAction(el) : null;
                const label = rawClean || aria || titleAttr || (iconAct ? iconAct.label : '');
                if (!label || label.length < 2 || label.length > 60) continue;
                if (!iconAct && /^[a-z0-9_]+$/.test(label)) continue;

                const isTab = el.getAttribute('role') === 'tab' || !!el.closest('[role="tablist"]');
                const isSafeDetail = /^(lihat|detail|tinjau|konfigurasi|komposisi|daftar|riwayat|log|graf|dag|simulator|tab|umum|model|sumber|integrasi|infrastruktur|tata)/i.test(label);
                const isCreate = includeCrud && /\b(tambah|buat|hubungkan|create|add|baru|unggah|upload)\b/i.test(label);
                const isEdit = includeCrud && ((iconAct && iconAct.kind === 'edit_form') || /^(edit|ubah|sunting|perbarui)\b/i.test(label));
                const isDelete = includeCrud && ((iconAct && iconAct.kind === 'delete_confirm') || /^(hapus|delete|remove)\b/i.test(label));

                let kind = '';
                if (isTab) kind = 'tab';
                else if (isCreate) kind = 'create_form';
                else if (isEdit) kind = 'edit_form';
                else if (isDelete) kind = 'delete_confirm';
                else if (isSafeDetail) kind = 'detail';
                else continue;

                // Sample at most 1 representative Create, Edit, and Delete trigger per module
                if (kind in seenKinds) {
                    if (seenKinds[kind] >= 1) continue;
                    seenKinds[kind] += 1;
                }
                const dedupKey = `${kind}::${label.toLowerCase()}`;
                if (seen.has(dedupKey)) continue;
                seen.add(dedupKey);

                const safeLabel = label.replace(/"/g, '\\"');
                const tag = el.tagName.toLowerCase();
                let sel = '';
                if (el.id) sel = `id:${el.id}`;
                else if (el.getAttribute('data-testid')) sel = `testid:${el.getAttribute('data-testid')}`;
                else if (aria) sel = `${tag}[aria-label="${aria.replace(/"/g, '\\"')}"]`;
                else if (titleAttr) sel = `${tag}[title="${titleAttr.replace(/"/g, '\\"')}"]`;
                else if (iconAct) sel = `button:has(:text-is("${iconAct.iconText}"))`;
                else sel = tag === 'a' ? `a:has-text("${safeLabel}")` : `button:has-text("${safeLabel}")`;

                out.push({
                    label,
                    selector: sel,
                    kind,
                    href: tag === 'a' ? (el.href || '') : ''
                });
            }
            return out;
        }""",
        include_crud,
    )

    always_blocked = ["bayar", "pay", "checkout", "logout", "keluar", "reset password"]
    safe_triggers = [
        t for t in raw_triggers
        if not any(bw in t["label"].lower() for bw in always_blocked)
    ][:max_subpages]

    sub_views: list[dict[str, Any]] = []
    origin_url = page.url

    for sub in safe_triggers:
        sub_label = sub["label"]
        sub_sel = sub["selector"]
        try:
            print(f"  ↳ [Sub-Eksplorasi] Membuka '{sub_label}'...", flush=True)
            if not headless:
                _show_live_banner(page, f"AI Sub-Eksplorasi: {sub_label}")
            _locate_with_fallback(page, sub_sel, sub_label).click(timeout=5000)
            _wait_page_ready(page, app)
            sub_elements = _extract_page_elements(page)[:25]
            sub_views.append(
                {
                    "label": sub_label,
                    "kind": sub["kind"],
                    "trigger_selector": sub_sel,
                    "url": page.url,
                    "elements": sub_elements,
                }
            )
            # Close modal/dialog (including custom Tailwind fixed inset-0 modals), or go back if URL changed
            _close_open_modals(page)
            if page.url != origin_url and _is_allowed_url(origin_url, app.allowed_domains):
                page.goto(origin_url, wait_until="domcontentloaded", timeout=15000)
                _wait_page_ready(page, app)
        except Exception:
            continue

    return sub_views


def explore_and_plan(
    app: AppConfig,
    app_dir: Path,
    logger: ManualLogger,
    max_pages: int | None = None,
    max_depth: int | None = None,
    override_modules: list[str] | None = None,
    headless: bool = True,
    force: bool = False,
) -> list[Path]:
    """Explore base_url with Playwright and use LLM to generate validated module YAML files."""
    import yaml
    from playwright.sync_api import sync_playwright
    from .llm import LLMClient

    llm = LLMClient(app.llm, logger=logger)
    modules_dir = app_dir / "modules"
    modules_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = app.output_dir / ".explore_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    written: list[Path] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            slow_mo=350 if not headless else 0,
        )
        try:
            state_path = ensure_login(browser, app, logger)
            ctx_kwargs: dict[str, Any] = {
                "viewport": {"width": app.viewport_width, "height": app.viewport_height},
                "locale": app.locale,
            }
            if state_path and state_path.exists():
                ctx_kwargs["storage_state"] = str(state_path)
            context = browser.new_context(**ctx_kwargs)
            explore_block_writes = {"active": True}
            explore_dismiss_dialogs = {"active": True}
            _install_context_guards(
                context,
                app,
                logger,
                allow_write=False,
                force_block_writes_ref=explore_block_writes,
            )
            page = context.new_page()
            _attach_page_handlers(
                page, app, logger, force_dismiss_dialogs_ref=explore_dismiss_dialogs
            )

            page.goto(app.base_url, wait_until="domcontentloaded", timeout=20000)
            _wait_page_ready(page, app)

            # Safely expand collapsed submenu accordions (never sidebar collapse/drawer toggles)
            try:
                page.evaluate(
                    r"""() => {
                        const skipRe = /close|collapse|sidebar|panel|drawer|toggle|menu/i;
                        document.querySelectorAll(
                            'nav details:not([open]) > summary, aside details:not([open]) > summary, nav [aria-expanded="false"][aria-controls], aside [aria-expanded="false"][aria-controls]'
                        ).forEach(el => {
                            const rect = el.getBoundingClientRect();
                            if (rect.width === 0 || rect.height === 0) return;
                            const hint = `${el.getAttribute('aria-label') || ''} ${el.textContent || ''}`;
                            if (skipRe.test(hint)) return;
                            try { el.click(); } catch (e) {}
                        });
                    }"""
                )
                page.wait_for_timeout(150)
            except Exception:
                pass

            nav_links: list[dict[str, str]] = page.evaluate(
                r"""() => {
                    function cleanText(el) {
                        const clone = el.cloneNode(true);
                        clone.querySelectorAll(
                            '.material-symbols-outlined, .material-symbols-rounded, .material-symbols-sharp, .material-icons, .fa, .fas, .far, .fab, .bi, svg, [aria-hidden="true"]'
                        ).forEach(n => n.remove());
                        return (clone.textContent || '').replace(/\s+/g, ' ').trim();
                    }
                    const out = [];
                    const seen = new Set();
                    for (const a of document.querySelectorAll('nav a[href], aside a[href], [role="menuitem"][href]')) {
                        const href = a.href;
                        const label = cleanText(a);
                        if (!href || !label || seen.has(href)) continue;
                        seen.add(href);
                        out.push({ href, label });
                    }
                    if (out.length === 0) {
                        for (const btn of document.querySelectorAll('nav button, aside button, [role="navigation"] button, [role="menuitem"], nav [role="button"], aside [role="button"]')) {
                            const rect = btn.getBoundingClientRect();
                            if (rect.width === 0 && rect.height === 0) continue;
                            const label = cleanText(btn);
                            if (!label || label.length > 60) continue;
                            // Skip icon-only toggle buttons (e.g. left_panel_close, dark_mode)
                            if (/^[a-z0-9_]+$/.test(label)) continue;
                            if (seen.has(label)) continue;
                            seen.add(label);
                            const safeLabel = label.replace(/"/g, '\\"');
                            const sel = btn.id
                                ? `id:${btn.id}`
                                : (btn.getAttribute('data-testid')
                                    ? `testid:${btn.getAttribute('data-testid')}`
                                    : `aside button:has-text("${safeLabel}"), nav button:has-text("${safeLabel}"), [role="navigation"] button:has-text("${safeLabel}")`);
                            out.push({ href: window.location.href, label, click_selector: sel });
                        }
                    }
                    return out;
                }"""
            )

            targets = select_explore_targets(
                app, nav_links, override_modules=override_modules
            )
            if max_pages is not None:
                targets = targets[:max_pages]

            if not targets and app.scope.mode == "all" and not override_modules:
                targets = [{"href": app.base_url, "label": "Beranda"}]

            for idx, target in enumerate(targets, start=1):
                url = target["href"]
                label = target["label"]
                mod_id = _slugify(label)
                out_yaml = modules_dir / f"{mod_id}.yaml"
                if out_yaml.exists() and not force:
                    out_yaml = modules_dir / f"{mod_id}.generated.yaml"
                    print(
                        f"[AI Eksplorasi {idx}/{len(targets)}] '{mod_id}.yaml' sudah ada -> menulis ke '{out_yaml.name}' (gunakan --force untuk menimpa).",
                        flush=True,
                    )

                print(
                    f"[AI Eksplorasi {idx}/{len(targets)}] Membuka '{label}' ({redact(url)})...",
                    flush=True,
                )
                click_sel = target.get("click_selector")
                try:
                    _close_open_modals(page)
                    if _has_open_modal(page):
                        page.goto(app.base_url, wait_until="domcontentloaded", timeout=20000)
                        _wait_page_ready(page, app)
                    if click_sel:
                        _locate_with_fallback(page, click_sel, label).click(timeout=10000)
                        _wait_page_ready(page, app)
                        url = page.url
                    else:
                        page.goto(url, wait_until="domcontentloaded", timeout=20000)
                        _wait_page_ready(page, app)
                except Exception as exc:
                    print(f"[AI Eksplorasi {idx}/{len(targets)}] Gagal membuka '{label}', dilewati: {exc}", flush=True)
                    logger.log_event("WARN", f"Gagal membuka menu '{label}': {exc}")
                    continue
                if not headless:
                    _show_live_banner(page, f"AI Menganalisis Menu: {label}")

                shot_tmp = tmp_dir / f"explore_{idx:02d}.png"
                _hide_live_banner(page)
                _apply_pii_mask(page, app.safety.mask_selectors)
                page.screenshot(path=str(shot_tmp), full_page=False)
                _remove_pii_mask(page)

                elements = _extract_page_elements(page)
                effective_depth = max_depth if max_depth is not None else app.scope.max_depth
                sub_views: list[dict[str, Any]] = []
                if effective_depth >= 2 and app.scope.max_subpages > 0:
                    sub_views = _discover_sub_views(
                        page, app, max_subpages=app.scope.max_subpages, headless=headless
                    )

                print(
                    f"[AI Eksplorasi {idx}/{len(targets)}] Merancang skenario '{label}' "
                    f"({len(sub_views)} sub-tampilan) dengan {app.llm.model}...",
                    flush=True,
                )
                plan = llm.plan_module_from_snapshot(
                    app=app,
                    module_id=mod_id,
                    module_title=label,
                    page_url=url,
                    elements=elements,
                    sub_views=sub_views,
                    screenshot_path=shot_tmp,
                )
                plan = sanitize_generated_plan(
                    plan,
                    module_label=label,
                    click_selector=click_sel,
                    base_url=app.base_url,
                )

                out_yaml.write_text(
                    yaml.safe_dump(plan, allow_unicode=True, sort_keys=False),
                    encoding="utf-8",
                )
                written.append(out_yaml)
                logger.log_event("INFO", f"AI merancang modul '{label}' -> {out_yaml}")

            logger.log_event("INFO", llm.usage_summary())
            context.close()
        finally:
            browser.close()

    return written
