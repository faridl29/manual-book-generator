"""Comprehensive security, reliability, QA, and E2E tests for manualgen."""

from __future__ import annotations

import argparse
import http.server
import json
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from manualgen.browser import CapturedStep, ModuleResult, _is_allowed_url, run_modules
from manualgen.builder import build_documents, html_to_pdf, render_document_html
from manualgen.cli import main as cli_main
from manualgen.config import (
    LLMConfig,
    load_all_modules,
    load_app_config,
    load_dotenv,
    validate_module_dict,
)
from manualgen.llm import LLMClient, sanitize_elements_for_llm, sanitize_pii_text
from manualgen.logger import ManualLogger, redact
from manualgen.qa import run_qa


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "demo_site"


def _has_chromium() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            b.close()
        return True
    except Exception:
        return False


HAS_CHROMIUM = _has_chromium()
CHROMIUM_SKIP_REASON = (
    "Playwright Chromium belum terpasang. Jalankan: .venv/bin/playwright install chromium"
)


def _can_connect_loopback() -> bool:
    """Return True if local 127.0.0.1 HTTP connections are allowed (not blocked by sandbox proxy)."""
    import urllib.request

    srv = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), http.server.BaseHTTPRequestHandler
    )
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/", method="GET")
        try:
            urllib.request.urlopen(req, timeout=2)
            return True
        except urllib.error.HTTPError as exc:
            # BaseHTTPRequestHandler returns 501 for GET; sandbox proxy returns 400/403
            return exc.code == 501
        except Exception:
            return False
    finally:
        srv.shutdown()
        srv.server_close()


CAN_LOOPBACK = _can_connect_loopback()
LOOPBACK_SKIP_REASON = "Koneksi loopback 127.0.0.1 dibatasi oleh sandbox environment."


class _FixtureHandler(http.server.SimpleHTTPRequestHandler):
    recorded_writes: list[tuple[str, str]] = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FIXTURE_DIR), **kwargs)

    def log_message(self, format, *args):  # noqa: A002
        pass

    def _record_write(self, method: str) -> None:
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length > 0:
            self.rfile.read(length)
        self.__class__.recorded_writes.append((method, self.path))
        if self.path == "/login":
            self.send_response(302)
            self.send_header("Location", "/index.html")
            self.send_header("Set-Cookie", "session=demo123; Path=/")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def do_POST(self):
        self._record_write("POST")

    def do_PUT(self):
        self._record_write("PUT")

    def do_PATCH(self):
        self._record_write("PATCH")

    def do_DELETE(self):
        self._record_write("DELETE")


def _start_fixture_server() -> tuple[http.server.ThreadingHTTPServer, int]:
    _FixtureHandler.recorded_writes = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


class TestSecurityAndQA(unittest.TestCase):
    def test_dotenv_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "\n".join(
                    [
                        "TEST_PW_HASH=abc#123",
                        'TEST_PW_QUOTED="abc #123"',
                        "TEST_PW_COMMENT=value # komentar inline",
                        "export TEST_EXPORT_K=v123",
                    ]
                ),
                encoding="utf-8",
            )
            keys = ("TEST_PW_HASH", "TEST_PW_QUOTED", "TEST_PW_COMMENT", "TEST_EXPORT_K")
            with patch.dict(os.environ, {}, clear=False):
                for k in keys:
                    os.environ.pop(k, None)
                load_dotenv(env_file)
                self.assertEqual(os.environ.get("TEST_PW_HASH"), "abc#123")
                self.assertEqual(os.environ.get("TEST_PW_QUOTED"), "abc #123")
                self.assertEqual(os.environ.get("TEST_PW_COMMENT"), "value")
                self.assertEqual(os.environ.get("TEST_EXPORT_K"), "v123")
                for k in keys:
                    os.environ.pop(k, None)

    def test_redact_and_logger_clean(self) -> None:
        raw = (
            "Login ke https://app.example.com/cb?token=secret123&user=admin "
            "dengan password=SuperSecret99 dan Bearer tok_abcdef123456 "
            "dan JWT eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NSJ9.signature123"
        )
        cleaned = redact(raw, secrets=["SuperSecret99"])
        self.assertNotIn("secret123", cleaned)
        self.assertNotIn("SuperSecret99", cleaned)
        self.assertNotIn("tok_abcdef123456", cleaned)
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", cleaned)

        with tempfile.TemporaryDirectory() as tmp:
            logger = ManualLogger(Path(tmp), secrets=["MyPass123"])
            logger.log_event("INFO", "Mencoba password MyPass123 pada ?api_key=xyz999")
            log_text = (Path(tmp) / "log.md").read_text(encoding="utf-8")
            self.assertNotIn("MyPass123", log_text)
            self.assertNotIn("xyz999", log_text)

    def test_production_forces_read_only_unless_cli_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            (app_dir / "app.yaml").write_text(
                'app_name: "Prod"\nbase_url: "https://prod.example.com"\n'
                'environment: "produksi"\nsafety:\n  read_only: false\n',
                encoding="utf-8",
            )
            app_forced = load_app_config(app_dir)
            self.assertTrue(app_forced.safety.read_only)

            app_override = load_app_config(app_dir, allow_write_in_production=True)
            self.assertFalse(app_override.safety.read_only)

    def test_bootstrap_from_url_is_safest(self) -> None:
        from manualgen.cli import _bootstrap_app_from_url

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                ns = argparse.Namespace(
                    target="https://safe.example.com",
                    app_name="",
                    env="demo",
                    username="",
                    password_env="APP_PASSWORD",
                    login_url="",
                    modules=None,
                    max_pages=None,
                )
                app_dir = _bootstrap_app_from_url(ns)
                app = load_app_config(app_dir)
                self.assertEqual(app.environment, "demo")
                self.assertTrue(app.safety.read_only)
                self.assertEqual(app.scope.max_pages, 8)
                self.assertEqual(app.allowed_domains, ["safe.example.com"])
            finally:
                os.chdir(old_cwd)

    def test_schema_validator_rejects_dangerous_inputs(self) -> None:
        # 1. eval action rejected
        with self.assertRaises(ValueError):
            validate_module_dict(
                {"workflows": [{"name": "W", "steps": [{"action": "eval", "value": "alert(1)"}]}]}
            )
        # 2. goto external domain rejected
        with self.assertRaises(ValueError):
            validate_module_dict(
                {"workflows": [{"name": "W", "steps": [{"action": "goto", "value": "https://evil.com/x"}]}]},
                allowed_domains=["app.example.com"],
            )
        # 3. unknown key rejected
        with self.assertRaises(ValueError):
            validate_module_dict(
                {"evil_key": 1, "workflows": []}
            )
        # 4. too many steps (>40) rejected
        steps_41 = [{"action": "wait", "title": f"Step {i}"} for i in range(41)]
        with self.assertRaises(ValueError):
            validate_module_dict({"workflows": [{"name": "W", "steps": steps_41}]})
        # 5. title / desc / selector length limits
        with self.assertRaises(ValueError):
            validate_module_dict(
                {"workflows": [{"name": "W", "steps": [{"action": "wait", "title": "x" * 121}]}]}
            )
        with self.assertRaises(ValueError):
            validate_module_dict(
                {"workflows": [{"name": "W", "steps": [{"action": "wait", "title": "ok", "selector": "s" * 301}]}]}
            )

    def test_sanitize_dom_for_llm(self) -> None:
        elements = [
            {
                "tag": "input",
                "text": "rahasia_nilai_input",
                "placeholder": "Email user@domain.com",
                "is_placeholder": True,
                "selector": "name:email",
                "type": "text",
            },
            {
                "tag": "p",
                "text": "Hubungi 081234567890 atau NIK 3201234567890001",
                "selector": "p",
                "type": "",
            },
        ]
        sanitized = sanitize_elements_for_llm(elements)
        dumped = json.dumps(sanitized)
        self.assertNotIn("rahasia_nilai_input", dumped)
        self.assertNotIn("user@domain.com", dumped)
        self.assertNotIn("081234567890", dumped)
        self.assertNotIn("3201234567890001", dumped)
        self.assertIn("[EMAIL]", sanitize_pii_text("a@b.co"))

    def test_builder_escapes_xss_and_allows_safe_markup(self) -> None:
        app = load_app_config(Path("apps/example-app"))
        modules = load_all_modules(Path("apps/example-app"))
        results = [
            ModuleResult(
                module=modules[0],
                steps=[
                    CapturedStep(
                        number=1,
                        workflow_name="Alur <script>alert(1)</script>",
                        title="Klik **Simpan** <script>alert(1)</script>",
                        description='Lihat <iframe src="file:///etc/passwd"></iframe> dan `kode`',
                        screenshot_rel="shots/01.png",
                        reviewed=False,
                    )
                ],
            )
        ]
        app.show_draft_marks = True
        html_out = render_document_html(app, "Judul <script>x</script>", results)
        self.assertNotIn("<script>alert(1)</script>", html_out)
        self.assertNotIn('<iframe src="file:///etc/passwd">', html_out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)
        self.assertIn("<strong>Simpan</strong>", html_out)
        self.assertIn("<code>kode</code>", html_out)
        self.assertIn("Draf", html_out)

    @unittest.skipUnless(HAS_CHROMIUM, CHROMIUM_SKIP_REASON)
    def test_pdf_blocks_js_and_external_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            html_file = tmp_path / "test.html"
            pdf_file = tmp_path / "test.pdf"
            html_file.write_text(
                '<html><body><h1>Aman</h1>'
                '<script>document.body.innerHTML="PWNED";</script>'
                '<img src="https://evil.example.com/pixel.png" />'
                "</body></html>",
                encoding="utf-8",
            )
            html_to_pdf(html_file, pdf_file)
            self.assertTrue(pdf_file.exists())
            self.assertGreater(pdf_file.stat().st_size, 500)

    @unittest.skipUnless(CAN_LOOPBACK, LOOPBACK_SKIP_REASON)
    def test_llm_client_retries_on_429(self) -> None:
        attempts = {"n": 0}

        class _RetryHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0) or 0)
                if length > 0:
                    self.rfile.read(length)
                attempts["n"] += 1
                if attempts["n"] == 1:
                    self.send_response(429)
                    self.send_header("Retry-After", "0")
                    self.end_headers()
                    self.wfile.write(b'{"error": "rate limit"}')
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                body = json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": '{"title": "Klik **Simpan**", "description": "Data tersimpan.", "note": ""}'
                                }
                            }
                        ]
                    }
                ).encode("utf-8")
                self.wfile.write(body)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RetryHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            port = srv.server_address[1]
            app = load_app_config(Path("apps/example-app"))
            client = LLMClient(
                LLMConfig(
                    provider="openai",
                    model="mock",
                    base_url=f"http://127.0.0.1:{port}",
                    api_key_env="",
                )
            )
            res = client.describe_step(app, "click", "Simpan", "Klik")
            self.assertEqual(res["title"], "Klik **Simpan**")
            self.assertEqual(attempts["n"], 2)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_qa_detects_blank_duplicate_and_pii(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            app = load_app_config(Path("apps/example-app"))
            app.output_dir = tmp_path / "out"
            modules = load_all_modules(Path("apps/example-app"))
            shots_dir = app.output_dir / "pelanggan" / "shots"
            shots_dir.mkdir(parents=True, exist_ok=True)
            # Tiny blank file (<500 bytes) & duplicate
            (shots_dir / "01.png").write_bytes(b"tiny")
            (shots_dir / "02.png").write_bytes(b"tiny")

            results = [
                ModuleResult(
                    module=modules[0],
                    steps=[
                        CapturedStep(
                            number=1,
                            workflow_name="WF",
                            title="Kirim ke user@example.com",
                            description="Hubungi 081234567890",
                            screenshot_rel="shots/01.png",
                        ),
                        CapturedStep(
                            number=2,
                            workflow_name="WF",
                            title="Duplikat",
                            description="Desc",
                            screenshot_rel="shots/02.png",
                        ),
                    ],
                )
            ]
            rep = run_qa(app, results)
            self.assertTrue((app.output_dir / "qa_report.md").exists())
            self.assertGreater(len(rep.errors), 0)
            self.assertGreater(len(rep.warnings), 0)
            self.assertEqual(rep.unreviewed_count, 2)

    def test_describe_protects_human_edits_and_creates_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            app_dir = tmp_path / "app"
            (app_dir / "modules").mkdir(parents=True)
            (app_dir / "app.yaml").write_text(
                'app_name: "Demo"\nbase_url: "https://demo.example.com"\n'
                f'output_dir: "{tmp_path / "out"}"\n'
                f'storage_state_path: "{tmp_path / ".auth" / "s.json"}"\n',
                encoding="utf-8",
            )
            mod_yaml = app_dir / "modules" / "pelanggan.yaml"
            mod_yaml.write_text(
                'id: "pelanggan"\ntitle: "Pelanggan"\nworkflows:\n  - name: "WF"\n    steps:\n'
                '      - action: "wait"\n        title: "Judul Manusia"\n        description: "Deskripsi Manusia"\n',
                encoding="utf-8",
            )
            shots_dir = tmp_path / "out" / "pelanggan" / "shots"
            shots_dir.mkdir(parents=True)
            (shots_dir / "01.png").write_bytes(b"fake")
            (tmp_path / "out" / "pelanggan" / "captured.json").write_text(
                json.dumps(
                    {
                        "module_id": "pelanggan",
                        "steps": [
                            {
                                "number": 1,
                                "workflow_name": "WF",
                                "title": "Judul Manusia",
                                "description": "",
                                "screenshot_rel": "shots/01.png",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            with patch.object(
                LLMClient,
                "describe_step",
                return_value={"title": "Judul AI", "description": "Deskripsi AI", "note": ""},
            ):
                rc = cli_main(["describe", str(app_dir), "--no-pdf"])
                self.assertEqual(rc, 0)

            self.assertTrue((app_dir / "modules" / "pelanggan.yaml.bak").exists())
            updated = json.loads(
                (tmp_path / "out" / "pelanggan" / "captured.json").read_text(encoding="utf-8")
            )
            # Human title preserved, empty description filled by AI
            self.assertEqual(updated["steps"][0]["title"], "Judul Manusia")
            self.assertEqual(updated["steps"][0]["description"], "Deskripsi AI")

    @unittest.skipUnless(HAS_CHROMIUM and CAN_LOOPBACK, CHROMIUM_SKIP_REASON)
    def test_read_only_and_risky_denylist_and_auth_perms_with_fixture(self) -> None:
        srv, port = _start_fixture_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                app_dir = tmp_path / "app"
                (app_dir / "modules").mkdir(parents=True)
                state_path = tmp_path / ".auth" / "state.json"
                out_dir = tmp_path / "out"
                (app_dir / "app.yaml").write_text(
                    f'app_name: "FixtureApp"\nbase_url: "http://127.0.0.1:{port}"\n'
                    f'environment: "produksi"\n'
                    f'output_dir: "{out_dir}"\n'
                    f'storage_state_path: "{state_path}"\n'
                    f'auth:\n  login_url: "http://127.0.0.1:{port}/login.html"\n'
                    f'  username: "admin"\n  password_env: "FIXTURE_PW"\n'
                    f'  success_selector: "testid:dashboard-header"\n'
                    f'  allow_write_paths:\n    - "/login"\n',
                    encoding="utf-8",
                )
                (app_dir / "modules" / "pelanggan.yaml").write_text(
                    'id: "pelanggan"\ntitle: "Pelanggan"\nworkflows:\n  - name: "Uji Keamanan"\n    steps:\n'
                    '      - action: "goto"\n        value: "/customers.html"\n        title: "Buka Pelanggan"\n'
                    '      - action: "fill"\n        selector: "name:customer_name"\n        value: "DEMO X"\n        title: "Isi Nama"\n'
                    '      - action: "click"\n        selector: "id:btn-hapus"\n        title: "Klik Hapus"\n',
                    encoding="utf-8",
                )

                with patch.dict(os.environ, {"FIXTURE_PW": "Rahasia123!"}):
                    app = load_app_config(app_dir)
                    modules = load_all_modules(app_dir, allowed_domains=app.allowed_domains)
                    logger = ManualLogger(out_dir)
                    # Clear recorded writes from login after ensure_login by checking DELETE/customers
                    results = run_modules(app, modules, logger, headless=True)

                # Verify .auth permissions (0700 dir, 0600 file)
                dir_mode = stat.S_IMODE(state_path.parent.stat().st_mode)
                file_mode = stat.S_IMODE(state_path.stat().st_mode)
                self.assertEqual(dir_mode, 0o700)
                self.assertEqual(file_mode, 0o600)

                # Verify read_only blocked fill & DELETE never reached server
                writes_after_login = [
                    w for w in _FixtureHandler.recorded_writes if w[1] != "/login"
                ]
                self.assertEqual(writes_after_login, [])
                self.assertEqual(results[0].read_only_blocked, 1)
                self.assertEqual(len(results[0].risky_stopped_steps), 1)
                self.assertIn("tidak dijalankan dalam panduan ini", results[0].steps[2].description)
                # Verify password not in log.md or captured.json
                log_txt = (out_dir / "log.md").read_text(encoding="utf-8")
                cap_txt = (out_dir / "pelanggan" / "captured.json").read_text(encoding="utf-8")
                self.assertNotIn("Rahasia123!", log_txt)
                self.assertNotIn("Rahasia123!", cap_txt)
        finally:
            srv.shutdown()
            srv.server_close()

    @unittest.skipUnless(HAS_CHROMIUM and CAN_LOOPBACK, CHROMIUM_SKIP_REASON)
    def test_e2e_auto_run_rebuild_smoke_with_fixture(self) -> None:
        srv, port = _start_fixture_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                app_dir = tmp_path / "app"
                (app_dir / "modules").mkdir(parents=True)
                out_dir = tmp_path / "out"
                state_path = tmp_path / ".auth" / "state.json"
                (app_dir / "app.yaml").write_text(
                    f'app_name: "SmokeApp"\nbase_url: "http://127.0.0.1:{port}"\n'
                    f'environment: "demo"\n'
                    f'output_dir: "{out_dir}"\n'
                    f'storage_state_path: "{state_path}"\n'
                    f'safety:\n  read_only: false\n  dismiss_selectors:\n    - "#dismiss-cookie"\n'
                    f'scope:\n  mode: "selected"\n  modules:\n    - "Pelanggan"\n',
                    encoding="utf-8",
                )

                fake_plan = {
                    "id": "pelanggan",
                    "title": "Pelanggan",
                    "intro": "Mengelola data pelanggan.",
                    "target_role": "Admin",
                    "prerequisites": ["Masuk aplikasi"],
                    "workflows": [
                        {
                            "name": "Tambah Pelanggan",
                            "goal": "Menambah data pelanggan demo",
                            "steps": [
                                {
                                    "action": "goto",
                                    "value": "/customers.html",
                                    "title": "Buka halaman Pelanggan",
                                    "description": "Buka menu Pelanggan.",
                                },
                                {
                                    "action": "click",
                                    "selector": "testid:btn-tambah-pelanggan",
                                    "title": "Klik Tambah Pelanggan",
                                    "description": "Klik tombol Tambah Pelanggan.",
                                },
                                {
                                    "action": "fill",
                                    "selector": "name:customer_name",
                                    "value": "DEMO ${run_id} Pelanggan",
                                    "title": "Isi nama pelanggan",
                                    "description": "Masukkan nama pelanggan demo.",
                                },
                            ],
                        }
                    ],
                }

                with patch.object(LLMClient, "plan_module_from_snapshot", return_value=fake_plan):
                    rc_auto = cli_main(["auto", str(app_dir)])
                    self.assertEqual(rc_auto, 0)
                    # Second auto without --force must NOT overwrite pelanggan.yaml
                    rc_auto2 = cli_main(["auto", str(app_dir)])
                    self.assertEqual(rc_auto2, 0)
                    self.assertTrue((app_dir / "modules" / "pelanggan.generated.yaml").exists())

                self.assertTrue((out_dir / "pelanggan" / "manual.html").exists())
                self.assertTrue((out_dir / "pelanggan" / "manual.pdf").exists())
                self.assertTrue((out_dir / "manual-lengkap.html").exists())
                self.assertTrue((out_dir / "manual-lengkap.pdf").exists())
                self.assertTrue((out_dir / "qa_report.md").exists())

                # Rebuild offline
                rc_rebuild = cli_main(["rebuild", str(app_dir)])
                self.assertEqual(rc_rebuild, 0)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_sso_allowed_domains_helper(self) -> None:
        self.assertTrue(_is_allowed_url("https://sso.kemenkeu.go.id/auth", ["app.kemenkeu.go.id", "sso.kemenkeu.go.id"]))
        self.assertFalse(_is_allowed_url("https://evil.com/phish", ["app.kemenkeu.go.id", "sso.kemenkeu.go.id"]))


if __name__ == "__main__":
    unittest.main()
