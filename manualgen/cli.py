"""CLI for Manual Book Generator (manualgen)."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import urlparse

import yaml

from .browser import (
    SessionExpiredError,
    explore_and_plan,
    manual_login,
    run_modules,
)
from .builder import build_documents, load_captured_results
from .config import load_all_modules, load_app_config
from .llm import LLMClient
from .logger import ManualLogger, redact
from .qa import run_qa


EXIT_SUCCESS = 0
EXIT_PARTIAL_OR_QA_FAIL = 1
EXIT_CONFIG_ERROR = 2
EXIT_SECURITY_VIOLATION = 3


def _sync_config_snapshot(app_dir: Path, output_dir: Path) -> None:
    """Copy YAML configs into <output_dir>/config/ and write config/README.md."""
    cfg_out = output_dir / "config"
    cfg_out.mkdir(parents=True, exist_ok=True)
    shutil.copy2(app_dir / "app.yaml", cfg_out / "app.yaml")

    mod_src = app_dir / "modules"
    mod_dst = cfg_out / "modules"
    if mod_dst.exists():
        shutil.rmtree(mod_dst)
    shutil.copytree(mod_src, mod_dst)

    readme = cfg_out / "README.md"
    readme.write_text(
        f"""# Konfigurasi & Cara Menjalankan Ulang

Konfigurasi di folder ini berasal dari `{app_dir}`.

Untuk menjalankan ulang saat tampilan aplikasi berubah:

```bash
python manualgen.py run {app_dir}
```

Untuk merakit ulang HTML/PDF tanpa membuka browser:

```bash
python manualgen.py rebuild {app_dir}
```
""",
        encoding="utf-8",
    )


def _bootstrap_app_from_url(args: argparse.Namespace) -> Path:
    """Create apps/<domain-slug>/app.yaml with safest defaults when user passes a URL directly."""
    url = args.target.rstrip("/")
    parsed = urlparse(url)
    slug = re.sub(r"[^a-z0-9]+", "-", parsed.netloc.lower()).strip("-") or "web-app"
    app_dir = Path("apps") / slug
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "modules").mkdir(exist_ok=True)

    allow_write_flag = bool(getattr(args, "allow_write", False))
    read_only_flag = bool(getattr(args, "read_only", False))
    host_only = (parsed.hostname or "").lower()
    is_local_or_private = host_only in {"localhost", "127.0.0.1", "0.0.0.0"} or host_only.startswith(
        ("10.", "192.168.", "172.16.", "172.17.", "172.18.", "172.19.", "172.2", "172.3")
    )
    app_file = app_dir / "app.yaml"
    if not app_file.exists():
        auth_block: dict[str, str] = {}
        if getattr(args, "username", ""):
            auth_block = {
                "login_url": getattr(args, "login_url", "") or url,
                "username": args.username,
                "password_env": getattr(args, "password_env", "") or "APP_PASSWORD",
            }
        env_val = getattr(args, "env", "") or "demo"
        if env_val == "produksi" or read_only_flag:
            read_only_default = True
        elif allow_write_flag or is_local_or_private:
            read_only_default = False
        else:
            read_only_default = True
        data = {
            "app_name": getattr(args, "app_name", "") or parsed.netloc,
            "base_url": url,
            "environment": env_val,
            "output_dir": f"./manual-output/{slug}",
            "storage_state_path": f".auth/{slug}_state.json",
            "auth": auth_block,
            "safety": {
                "read_only": read_only_default,
            },
            "scope": {
                "mode": "selected" if getattr(args, "modules", None) else "all",
                "modules": getattr(args, "modules", None) or [],
                "exclude": ["logout", "keluar"],
                "max_pages": getattr(args, "max_pages", None) or 8,
                "allowed_domains": [parsed.netloc],
            },
        }
        app_file.write_text(
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
    else:
        existing = yaml.safe_load(app_file.read_text(encoding="utf-8")) or {}
        changed = False
        auth = existing.setdefault("auth", {})
        if getattr(args, "username", "") and auth.get("username") != args.username:
            auth["username"] = args.username
            changed = True
        if getattr(args, "password_env", "") and auth.get("password_env") != args.password_env:
            auth["password_env"] = args.password_env
            changed = True
        if getattr(args, "login_url", "") and auth.get("login_url") != args.login_url:
            auth["login_url"] = args.login_url
            changed = True
        if read_only_flag:
            safety = existing.setdefault("safety", {})
            if safety.get("read_only") is not True:
                safety["read_only"] = True
                changed = True
        elif (allow_write_flag or is_local_or_private) and existing.get("environment") != "produksi":
            safety = existing.setdefault("safety", {})
            if safety.get("read_only") is not False:
                safety["read_only"] = False
                changed = True
        if changed:
            app_file.write_text(
                yaml.safe_dump(existing, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
    return app_dir


def _resolve_app_dir(args: argparse.Namespace) -> Path:
    if args.target.startswith(("http://", "https://")):
        return _bootstrap_app_from_url(args)
    return Path(args.target)


def _print_run_summary(
    results: list[Any],
    qa_report: Any | None,
    output_dir: Path,
) -> None:
    total_mods = len(results)
    total_steps = sum(len(r.steps) for r in results)
    skipped = sum(len(r.skipped_steps) for r in results)
    risky = sum(len(r.risky_stopped_steps) for r in results)
    ro_blocked = sum(getattr(r, "read_only_blocked", 0) for r in results)
    succeeded = total_steps - skipped

    print("\n=== RINGKASAN EKSEKUSI ===")
    print(f"Modul selesai       : {total_mods}")
    print(f"Langkah sukses      : {succeeded}/{total_steps}")
    print(f"Langkah dilewati    : {skipped} (diblokir read_only: {ro_blocked})")
    print(f"Risky stop          : {risky}")
    if qa_report is not None:
        print(
            f"Temuan QA           : {len(qa_report.errors)} error, "
            f"{len(qa_report.warnings)} warning, {qa_report.unreviewed_count} belum reviewed"
        )
        print(f"Laporan QA          : {qa_report.report_path}")
    print(f"Direktori output    : {output_dir}")


def cmd_validate(args: argparse.Namespace) -> int:
    app_dir = _resolve_app_dir(args)
    allow_write = bool(getattr(args, "allow_write_in_production", False))
    app = load_app_config(app_dir, allow_write_in_production=allow_write)
    modules = load_all_modules(app_dir, args.modules, allowed_domains=app.allowed_domains)
    print(
        f"Valid: {app.app_name} ({app.environment}) - {len(modules)} modul siap dijalankan."
    )
    return EXIT_SUCCESS


def cmd_login(args: argparse.Namespace) -> int:
    app_dir = _resolve_app_dir(args)
    allow_write = bool(getattr(args, "allow_write_in_production", False))
    app = load_app_config(app_dir, allow_write_in_production=allow_write)
    logger = ManualLogger(app.output_dir)
    if args.manual:
        state_path = manual_login(app, logger)
        print(f"Sesi login manual tersimpan di: {state_path}")
        return EXIT_SUCCESS
    from playwright.sync_api import sync_playwright
    from .browser import ensure_login

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        try:
            state_path = ensure_login(browser, app, logger)
            print(f"Sesi login tersimpan di: {state_path}")
        finally:
            browser.close()
    return EXIT_SUCCESS


def _clean_stale_module_dirs(output_dir: Path, active_ids: set[str]) -> None:
    """Remove orphaned module directories from output_dir when --clean is requested."""
    if not output_dir.exists():
        return
    reserved = {"config", ".explore_tmp"}
    for child in output_dir.iterdir():
        if not child.is_dir() or child.name in reserved or child.name in active_ids:
            continue
        if any((child / marker).exists() for marker in ("captured.json", "manual.html", "shots")):
            shutil.rmtree(child)


def cmd_run(args: argparse.Namespace) -> int:
    app_dir = _resolve_app_dir(args)
    allow_write = bool(getattr(args, "allow_write_in_production", False))
    app = load_app_config(app_dir, allow_write_in_production=allow_write)
    modules = load_all_modules(app_dir, args.modules, allowed_domains=app.allowed_domains)
    if getattr(args, "clean", False):
        _clean_stale_module_dirs(app.output_dir, {m.id for m in modules})
    logger = ManualLogger(app.output_dir)

    if app.environment == "produksi" and allow_write:
        logger.log_event(
            "WARN",
            "PERINGATAN KERAS: --allow-write-in-production aktif pada environment produksi!",
        )

    logger.log_phase(
        "Fase 0-2: Persiapan & Konfigurasi",
        f"Aplikasi: {app.app_name} ({app.environment}, read_only={app.safety.read_only}), modul target: {[m.id for m in modules]}.",
    )
    _sync_config_snapshot(app_dir, app.output_dir)

    results = run_modules(app, modules, logger, headless=not args.headed)
    total_steps = sum(len(r.steps) for r in results)
    total_skipped = sum(len(r.skipped_steps) for r in results)
    total_risky = sum(len(r.risky_stopped_steps) for r in results)

    logger.log_phase(
        "Fase 3: Eksekusi & Tangkapan Layar",
        f"Selesai menjalankan {len(results)} modul ({total_steps} langkah, "
        f"{total_skipped} dilewati, {total_risky} berhenti sebelum aksi berisiko).",
    )

    generated = build_documents(app, results, render_pdf=not args.no_pdf)
    logger.log_phase(
        "Fase 4-5: Perakitan Dokumen",
        f"Berhasil membuat {len(generated)} file keluaran di {app.output_dir}.",
    )

    qa_report = run_qa(app, results)
    _print_run_summary(results, qa_report, app.output_dir)
    for path in generated:
        print(f" - {path}")

    if total_skipped > 0 or qa_report.errors:
        return EXIT_PARTIAL_OR_QA_FAIL
    return EXIT_SUCCESS


def cmd_rebuild(args: argparse.Namespace) -> int:
    app_dir = _resolve_app_dir(args)
    app = load_app_config(app_dir)
    modules = load_all_modules(app_dir, args.modules, allowed_domains=app.allowed_domains)
    results = load_captured_results(app, modules)
    generated = build_documents(app, results, render_pdf=not args.no_pdf)
    print(f"Rebuild selesai! {len(generated)} file diperbarui di: {app.output_dir}")
    return EXIT_SUCCESS


def cmd_auto(args: argparse.Namespace) -> int:
    """Explore web app, let LLM generate module YAMLs, then run & build."""
    app_dir = _resolve_app_dir(args)
    allow_write = bool(getattr(args, "allow_write_in_production", False))
    app = load_app_config(app_dir, allow_write_in_production=allow_write)
    logger = ManualLogger(app.output_dir)

    if app.environment == "produksi" and allow_write:
        logger.log_event(
            "WARN",
            "PERINGATAN KERAS: --allow-write-in-production aktif pada environment produksi!",
        )

    scope_desc = (
        f"modul {args.modules}"
        if args.modules
        else (
            f"modul {app.scope.modules}"
            if app.scope.mode == "selected"
            else "seluruh aplikasi"
        )
    )
    logger.log_phase(
        "Fase 1-2 (AI): Eksplorasi & Perancangan Skenario",
        f"Menggunakan {app.llm.provider}/{app.llm.model} untuk {scope_desc} di {app.base_url}.",
    )
    written = explore_and_plan(
        app,
        app_dir,
        logger,
        max_pages=args.max_pages,
        max_depth=args.max_depth,
        override_modules=args.modules,
        headless=not args.headed,
        force=bool(getattr(args, "force", False)),
    )
    print(f"AI menghasilkan {len(written)} file modul YAML.")
    # Only run newly created primary module stems (not *.generated.yaml if skipped)
    primary_stems = [
        p.stem for p in written if not p.name.endswith(".generated.yaml")
    ]
    if not primary_stems:
        print(
            "Modul lama dilindungi (lihat *.generated.yaml). Jalankan 'auto --force' untuk menimpa atau 'run' untuk menjalankan modul yang ada."
        )
        return EXIT_SUCCESS
    args.modules = primary_stems
    return cmd_run(args)


def cmd_describe(args: argparse.Namespace) -> int:
    """Use configured LLM to refine empty step titles/descriptions from screenshots."""
    app_dir = _resolve_app_dir(args)
    app = load_app_config(app_dir)
    modules = load_all_modules(app_dir, args.modules, allowed_domains=app.allowed_domains)
    results = load_captured_results(app, modules)
    logger = ManualLogger(app.output_dir)
    llm = LLMClient(app.llm, logger=logger)
    overwrite = bool(getattr(args, "overwrite", False))

    for mr in results:
        mod_dir = app.output_dir / mr.module.id
        # Backup module YAML before updating
        yaml_path = app_dir / "modules" / f"{mr.module.id}.yaml"
        if yaml_path.exists():
            shutil.copy2(yaml_path, yaml_path.with_suffix(".yaml.bak"))

        for step in mr.steps:
            if step.skipped or not step.screenshot_rel:
                continue
            need_title = overwrite or not (step.title or "").strip()
            need_desc = overwrite or not (step.description or "").strip()
            if not need_title and not need_desc:
                continue
            shot_path = mod_dir / step.screenshot_rel
            refined = llm.describe_step(
                app=app,
                action="step",
                current_title=step.title,
                current_desc=step.description,
                screenshot_path=shot_path,
            )
            if need_title and refined["title"]:
                step.title = refined["title"]
            if need_desc and refined["description"]:
                step.description = refined["description"]
            if refined["note"] and (overwrite or not step.note):
                step.note = refined["note"]

        # Persist refined titles/descriptions back into the module YAML so re-runs keep them
        if yaml_path.exists():
            raw_mod = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
            step_by_num = {s.number: s for s in mr.steps}
            counter = 0
            yaml_changed = False
            for wf_dict in raw_mod.get("workflows", []):
                for st_dict in wf_dict.get("steps", []):
                    if str(st_dict.get("action", "")).lower() == "setup":
                        continue
                    counter += 1
                    cap_st = step_by_num.get(counter)
                    if cap_st is None:
                        continue
                    if st_dict.get("title") != cap_st.title:
                        st_dict["title"] = cap_st.title
                        yaml_changed = True
                    if st_dict.get("description") != cap_st.description:
                        st_dict["description"] = cap_st.description
                        yaml_changed = True
                    if cap_st.note and st_dict.get("note") != cap_st.note:
                        st_dict["note"] = cap_st.note
                        yaml_changed = True
            if yaml_changed:
                yaml_path.write_text(
                    yaml.safe_dump(raw_mod, allow_unicode=True, sort_keys=False),
                    encoding="utf-8",
                )

        meta_path = mod_dir / "captured.json"
        if meta_path.exists():
            shutil.copy2(meta_path, mod_dir / "captured.json.bak")
        meta_path.write_text(
            json.dumps(
                {
                    "module_id": mr.module.id,
                    "title": mr.module.title,
                    "intro": mr.module.intro,
                    "target_role": mr.module.target_role,
                    "prerequisites": mr.module.prerequisites,
                    "steps": [s.__dict__ for s in mr.steps],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    logger.log_event("INFO", llm.usage_summary())
    generated = build_documents(app, results, render_pdf=not args.no_pdf)
    print(f"Describe selesai! {len(generated)} file diperbarui di: {app.output_dir}")
    return EXIT_SUCCESS


def cmd_qa(args: argparse.Namespace) -> int:
    app_dir = _resolve_app_dir(args)
    app = load_app_config(app_dir)
    modules = load_all_modules(app_dir, args.modules, allowed_domains=app.allowed_domains)
    results = load_captured_results(app, modules)
    logger = ManualLogger(app.output_dir)
    llm_client = LLMClient(app.llm, logger=logger) if args.vision else None
    report = run_qa(app, results, vision=bool(args.vision), llm_client=llm_client)
    print(
        f"QA selesai: {len(report.errors)} error, {len(report.warnings)} warning, "
        f"{report.unreviewed_count} langkah belum reviewed."
    )
    print(f"Laporan QA: {report.report_path}")
    return EXIT_PARTIAL_OR_QA_FAIL if report.errors else EXIT_SUCCESS


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="manualgen",
        description="Generator Manual Book otomatis dari aplikasi web menggunakan Playwright.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    for name, help_text in (
        ("validate", "Validasi konfigurasi app.yaml dan modul YAML."),
        ("run", "Jalankan browser, tangkap screenshot, dan rakit HTML/PDF."),
        ("rebuild", "Rakit ulang HTML/PDF dari hasil tangkapan yang sudah ada."),
        ("auto", "Eksplorasi web dengan AI (LLM), buat YAML otomatis, lalu jalankan."),
        ("describe", "Perhalus judul & deskripsi langkah yang kosong dari screenshot menggunakan AI."),
        ("qa", "Jalankan pemeriksaan kualitas screenshot, PII, dan kelengkapan manual."),
        ("login", "Buka browser untuk login (gunakan --manual untuk OTP/CAPTCHA/2FA)."),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument(
            "target",
            help="Path folder aplikasi (mis. apps/ai-admin) atau URL langsung (mis. https://app.example.com)",
        )
        p.add_argument(
            "-m",
            "--modules",
            nargs="*",
            default=None,
            help="Nama modul spesifik. Kosongkan untuk semua modul.",
        )
        if name in {"run", "rebuild", "auto", "describe"}:
            p.add_argument(
                "--no-pdf",
                action="store_true",
                help="Hanya hasilkan HTML tanpa render PDF.",
            )
        if name in {"run", "auto", "login"}:
            p.add_argument(
                "--headed",
                action="store_true",
                help="Tampilkan jendela browser saat eksekusi.",
            )
        if name in {"validate", "run", "auto", "login"}:
            p.add_argument(
                "--allow-write-in-production",
                action="store_true",
                help="Izinkan aksi tulis di environment produksi (berbahaya, dicatat di log).",
            )
        if name in {"run", "auto"}:
            p.add_argument(
                "--clean",
                action="store_true",
                help="Hapus folder modul lama di output_dir yang tidak termasuk eksekusi saat ini.",
            )
        if name == "auto":
            p.add_argument("--app-name", default="", help="Nama aplikasi (untuk mode URL langsung).")
            p.add_argument("--env", default="demo", choices=["staging", "demo", "produksi"], help="Lingkungan aplikasi (default: demo).")
            p.add_argument("--username", default="", help="Username login (opsional, untuk mode URL langsung).")
            p.add_argument("--password-env", default="APP_PASSWORD", help="Nama env var password (default: APP_PASSWORD).")
            p.add_argument("--login-url", default="", help="URL login jika berbeda dari base URL.")
            p.add_argument(
                "--allow-write",
                action="store_true",
                help="Aktifkan mode CRUD komprehensif (read_only=false) di staging/demo.",
            )
            p.add_argument(
                "--read-only",
                action="store_true",
                help="Paksa mode baca-saja (tanpa pengisian form CRUD).",
            )
            p.add_argument(
                "--max-pages",
                type=int,
                default=None,
                help="Batasi jumlah halaman yang dieksplorasi (override scope.max_pages).",
            )
            p.add_argument(
                "--max-depth",
                type=int,
                default=None,
                help="Kedalaman eksplorasi rekursif (1=halaman utama saja, 2=termasuk tab/sub-halaman; default: 2).",
            )
            p.add_argument(
                "--force",
                action="store_true",
                help="Timpa file modul YAML yang sudah ada.",
            )
        if name == "describe":
            p.add_argument(
                "--overwrite",
                action="store_true",
                help="Timpa judul/deskripsi yang sudah terisi (default hanya mengisi yang kosong).",
            )
        if name == "qa":
            p.add_argument(
                "--vision",
                action="store_true",
                help="Gunakan LLM untuk menilai kesesuaian screenshot dengan deskripsi langkah.",
            )
        if name == "login":
            p.add_argument(
                "--manual",
                action="store_true",
                help="Buka browser interaktif agar pengguna bisa login manual (OTP/CAPTCHA/2FA).",
            )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            return cmd_validate(args)
        if args.command == "run":
            return cmd_run(args)
        if args.command == "rebuild":
            return cmd_rebuild(args)
        if args.command == "auto":
            return cmd_auto(args)
        if args.command == "describe":
            return cmd_describe(args)
        if args.command == "qa":
            return cmd_qa(args)
        if args.command == "login":
            return cmd_login(args)
        return EXIT_CONFIG_ERROR
    except SessionExpiredError as exc:
        print(f"ERROR KEAMANAN/SESI: {redact(str(exc))}", file=sys.stderr)
        return EXIT_SECURITY_VIOLATION
    except (ValueError, FileNotFoundError) as exc:
        print(f"ERROR KONFIGURASI/VALIDASI: {redact(str(exc))}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    except Exception as exc:
        msg = redact(str(exc))
        print(f"ERROR: {msg}", file=sys.stderr)
        if "di luar domain" in msg.lower() or "diblokir" in msg.lower():
            return EXIT_SECURITY_VIOLATION
        return EXIT_PARTIAL_OR_QA_FAIL
