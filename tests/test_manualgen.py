"""Tests for manualgen config, selector resolution, logging, and HTML building."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from manualgen.browser import (
    CapturedStep,
    ModuleResult,
    _fallback_selectors,
    resolve_selector,
    sanitize_generated_plan,
    select_explore_targets,
)
from manualgen.builder import build_documents
from manualgen.cli import main as cli_main
from manualgen.config import LLMConfig, load_all_modules, load_app_config, load_dotenv
from manualgen.llm import LLMClient
from manualgen.logger import ManualLogger


class TestManualGen(unittest.TestCase):
    def test_example_app_validates(self) -> None:
        app_dir = Path("apps/example-app")
        app = load_app_config(app_dir)
        modules = load_all_modules(app_dir)
        self.assertEqual(app.app_name, "Aplikasi Demo")
        self.assertEqual(app.viewport_width, 1366)
        self.assertEqual(app.viewport_height, 768)
        self.assertEqual(app.locale, "id-ID")
        self.assertEqual(len(modules), 1)
        self.assertEqual(modules[0].id, "pelanggan")

    def test_production_defaults_to_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            (app_dir / "app.yaml").write_text(
                'app_name: "ProdApp"\nbase_url: "https://prod.example.com"\nenvironment: "produksi"\n',
                encoding="utf-8",
            )
            app = load_app_config(app_dir)
            self.assertTrue(app.safety.read_only)

    def test_storage_state_inside_output_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            (app_dir / "app.yaml").write_text(
                'app_name: "Test"\nbase_url: "https://example.com"\n'
                'output_dir: "./out"\nstorage_state_path: "./out/state.json"\n',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_app_config(app_dir)

    def test_resolve_selector_prefixes(self) -> None:
        self.assertEqual(resolve_selector("testid:btn-save"), '[data-testid="btn-save"]')
        self.assertEqual(resolve_selector("id:email"), "#email")
        self.assertEqual(resolve_selector("name:username"), '[name="username"]')
        self.assertEqual(resolve_selector("button:Simpan"), 'button:text-is("Simpan")')
        self.assertEqual(resolve_selector('button:has-text("Home")'), 'button:has-text("Home")')
        self.assertEqual(resolve_selector('button:text-is("Simpan")'), 'button:text-is("Simpan")')
        self.assertEqual(resolve_selector(".card > a"), ".card > a")

    def test_build_html_and_logger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            app_dir = Path("apps/example-app")
            app = load_app_config(app_dir)
            app.output_dir = tmp_path / "manual-output"
            modules = load_all_modules(app_dir)

            logger = ManualLogger(app.output_dir)
            logger.log_phase("Fase 1", "Eksplorasi selesai.")
            logger.log_event("INFO", "Semua menu terbaca.")
            log_text = (app.output_dir / "log.md").read_text(encoding="utf-8")
            self.assertIn("Fase 1", log_text)
            self.assertIn("Semua menu terbaca.", log_text)

            results = [
                ModuleResult(
                    module=modules[0],
                    steps=[
                        CapturedStep(
                            number=1,
                            workflow_name="Menambahkan Pelanggan Baru",
                            title="Buka halaman Pelanggan",
                            description="Buka menu Pelanggan dari navigasi utama.",
                            screenshot_rel="shots/01.png",
                            note="Pastikan koneksi stabil.",
                            note_type="tip",
                        )
                    ],
                )
            ]
            generated = build_documents(app, results, render_pdf=False)
            self.assertEqual(len(generated), 2)
            mod_html = (app.output_dir / "pelanggan" / "manual.html").read_text(
                encoding="utf-8"
            )
            combined_html = (app.output_dir / "manual-lengkap.html").read_text(
                encoding="utf-8"
            )
            self.assertIn("shots/01.png", mod_html)
            self.assertIn("pelanggan/shots/01.png", combined_html)
            self.assertIn("Daftar Isi", combined_html)

    def test_cli_validate(self) -> None:
        rc = cli_main(["validate", "apps/example-app"])
        self.assertEqual(rc, 0)

    def test_llm_config_and_client_mock(self) -> None:
        with patch("manualgen.config.load_dotenv"):
            with patch.dict(os.environ, {}, clear=False):
                for k in ("LLM_PROVIDER", "LLM_MODEL", "LLM_BASE_URL"):
                    os.environ.pop(k, None)
                app = load_app_config(Path("apps/example-app"))
        self.assertEqual(app.llm.provider, "openai")
        self.assertEqual(app.llm.model, "gpt-4o-mini")
        self.assertEqual(app.llm.api_key_env, "LLM_API_KEY")

        # Anthropic-compatible mock
        anthropic_client = LLMClient(
            LLMConfig(
                provider="anthropic",
                model="claude-3-5-sonnet-latest",
                api_key_env="TEST_LLM_KEY",
            )
        )
        fake_anthropic = {
            "content": [
                {
                    "text": '{"title": "Klik **Simpan**", "description": "Klik tombol Simpan untuk menyimpan data.", "note": ""}'
                }
            ]
        }
        with patch.dict(os.environ, {"TEST_LLM_KEY": "dummy-key"}):
            with patch("manualgen.llm._post_json", return_value=fake_anthropic):
                res = anthropic_client.describe_step(
                    app=app,
                    action="click",
                    current_title="Simpan",
                    current_desc="Klik simpan",
                )
        self.assertEqual(res["title"], "Klik **Simpan**")

        # Local Ollama (OpenAI-compatible without API key)
        ollama_client = LLMClient(
            LLMConfig(
                provider="openai",
                model="qwen2.5:7b",
                api_key_env="TEST_EMPTY_KEY",
                base_url="http://localhost:11434/v1",
            )
        )
        fake_openai = {
            "choices": [
                {
                    "message": {
                        "content": '{"title": "Buka Menu", "description": "Menu terbuka.", "note": ""}'
                    }
                }
            ]
        }
        with patch.dict(os.environ, {"TEST_EMPTY_KEY": ""}):
            with patch("manualgen.llm._post_json", return_value=fake_openai):
                res_ollama = ollama_client.describe_step(
                    app=app,
                    action="goto",
                    current_title="Menu",
                    current_desc="Buka",
                )
        self.assertEqual(res_ollama["title"], "Buka Menu")

    def test_load_dotenv_does_not_override_existing_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                'TEST_DOTENV_A="from_file"\nTEST_DOTENV_B="from_file"\n',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"TEST_DOTENV_B": "from_os"}, clear=False):
                os.environ.pop("TEST_DOTENV_A", None)
                load_dotenv(env_file)
                self.assertEqual(os.environ.get("TEST_DOTENV_A"), "from_file")
                self.assertEqual(os.environ.get("TEST_DOTENV_B"), "from_os")
                os.environ.pop("TEST_DOTENV_A", None)

    def test_scope_target_selection(self) -> None:
        app = load_app_config(Path("apps/example-app"))
        nav_links = [
            {"href": "https://demo.example.com/orders", "label": "Pesanan"},
            {"href": "https://demo.example.com/customers", "label": "Pelanggan"},
            {"href": "https://demo.example.com/logout", "label": "Logout"},
            {"href": "https://other-domain.com/ad", "label": "Iklan"},
        ]

        # Mode "all": excludes logout & external domain
        all_targets = select_explore_targets(app, nav_links)
        self.assertEqual([t["label"] for t in all_targets], ["Pesanan", "Pelanggan"])

        # Mode "selected": picks only matching modules + direct path
        app.scope.mode = "selected"
        app.scope.modules = ["Pelanggan", "/reports"]
        selected_targets = select_explore_targets(app, nav_links)
        self.assertEqual(
            [t["href"] for t in selected_targets],
            ["https://demo.example.com/customers", "https://demo.example.com/reports"],
        )

    def test_bootstrap_from_url(self) -> None:
        from manualgen.cli import _bootstrap_app_from_url
        import argparse

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                ns = argparse.Namespace(
                    target="https://admin.example.com",
                    app_name="AI Admin",
                    env="staging",
                    username="admin",
                    password_env="APP_PASSWORD",
                    login_url="",
                    modules=["Pesanan"],
                    max_pages=5,
                )
                app_dir = _bootstrap_app_from_url(ns)
                self.assertTrue((app_dir / "app.yaml").exists())
                app = load_app_config(app_dir)
                self.assertEqual(app.app_name, "AI Admin")
                self.assertEqual(app.scope.mode, "selected")
                self.assertEqual(app.scope.modules, ["Pesanan"])
            finally:
                os.chdir(old_cwd)

    def test_sanitize_generated_plan_spa(self) -> None:
        raw_plan = {
            "id": "mcp",
            "title": "MCP",
            "workflows": [
                {
                    "name": "Membuka Halaman MCP",
                    "steps": [
                        {"action": "goto", "value": "/", "title": "Buka beranda", "selector": ""},
                        {
                            "action": "click",
                            "value": "",
                            "title": "Klik menu **MCP** di sidebar",
                            "selector": 'button:has-text("terminal MCP")',
                        },
                        {
                            "action": "click",
                            "value": "",
                            "title": "Klik **Lihat Tools**",
                            "selector": 'button:has-text("visibility\nLihat Tools")',
                        },
                    ],
                }
            ],
        }
        proven = 'aside button:has-text("MCP"), nav button:has-text("MCP")'
        cleaned = sanitize_generated_plan(
            raw_plan,
            module_label="MCP",
            click_selector=proven,
            base_url="http://localhost:3000",
        )
        steps = cleaned["workflows"][0]["steps"]
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0]["selector"], proven)
        self.assertEqual(steps[1]["selector"], 'button:has-text("Lihat Tools")')

    def test_fallback_selectors(self) -> None:
        fbs = _fallback_selectors(
            'button:has-text("terminal MCP")',
            step_title="Klik menu **MCP** di sidebar",
        )
        self.assertIn('button:has-text("MCP")', fbs)
        self.assertIn('a:has-text("MCP")', fbs)

    def test_all_page_evaluate_js_syntax(self) -> None:
        import ast
        import shutil
        import subprocess

        if not shutil.which("node"):
            self.skipTest("node not installed")
        tree = ast.parse(Path("manualgen/browser.py").read_text(encoding="utf-8"))
        checked = 0
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "evaluate"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                js = node.args[0].value
                proc = subprocess.run(
                    ["node", "-e", f'new Function("return (" + {js!r} + ")")'],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"JS syntax error at manualgen/browser.py:{node.lineno}: {proc.stderr}",
                )
                checked += 1
        self.assertGreaterEqual(checked, 10)

    def test_builder_renumbers_skipped_steps_and_embeds_logo_and_appendix(self) -> None:
        from manualgen.builder import _resolve_logo_src, render_document_html

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            logo_file = tmp_path / "logo.png"
            logo_file.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            data_uri = _resolve_logo_src(str(logo_file))
            self.assertTrue(data_uri.startswith("data:image/png;base64,"))

            app = load_app_config(Path("apps/example-app"))
            app.branding.logo_path = str(logo_file)
            modules = load_all_modules(Path("apps/example-app"))
            results = [
                ModuleResult(
                    module=modules[0],
                    steps=[
                        CapturedStep(number=1, workflow_name="Alur A", title="Langkah Satu", description="D1"),
                        CapturedStep(number=2, workflow_name="Alur A", title="Langkah Gagal", description="D2", skipped=True),
                        CapturedStep(
                            number=3,
                            workflow_name="Alur A",
                            title="Langkah Tiga",
                            description="D3",
                            risky_stopped=True,
                        ),
                    ],
                )
            ]
            combined = render_document_html(app, "Buku Panduan", results, combined=True)
            self.assertIn('<span class="step-num">1</span>', combined)
            self.assertIn('<span class="step-num">2</span>', combined)
            self.assertNotIn('<span class="step-num">3</span>', combined)
            self.assertIn("data:image/png;base64,", combined)
            self.assertIn("LAMPIRAN", combined)

    def test_clean_stale_dirs_and_allow_write_bootstrap(self) -> None:
        import argparse
        from manualgen.cli import _bootstrap_app_from_url, _clean_stale_module_dirs

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            stale = tmp_path / "beranda"
            stale.mkdir()
            (stale / "manual.html").write_text("old", encoding="utf-8")
            active = tmp_path / "home"
            active.mkdir()
            (active / "manual.html").write_text("new", encoding="utf-8")
            _clean_stale_module_dirs(tmp_path, {"home"})
            self.assertFalse(stale.exists())
            self.assertTrue(active.exists())

            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                ns = argparse.Namespace(
                    target="https://staging.example.com",
                    app_name="StagingApp",
                    env="staging",
                    username="",
                    password_env="APP_PASSWORD",
                    login_url="",
                    modules=None,
                    max_pages=5,
                    allow_write=True,
                )
                app_dir = _bootstrap_app_from_url(ns)
                app = load_app_config(app_dir)
                self.assertFalse(app.safety.read_only)

                # Localhost automatically enables CRUD (read_only=False) without --allow-write
                ns_local = argparse.Namespace(
                    target="http://localhost:3000",
                    app_name="LocalApp",
                    env="demo",
                    username="",
                    password_env="APP_PASSWORD",
                    login_url="",
                    modules=None,
                    max_pages=8,
                    allow_write=False,
                    read_only=False,
                )
                local_dir = _bootstrap_app_from_url(ns_local)
                local_app = load_app_config(local_dir)
                self.assertFalse(local_app.safety.read_only)
            finally:
                os.chdir(old_cwd)

    def test_open_confirm_action_and_select_options_sanitization(self) -> None:
        from manualgen.config import validate_module_dict
        from manualgen.llm import sanitize_elements_for_llm

        plan = {
            "id": "agents",
            "title": "Agents",
            "workflows": [
                {
                    "name": "Hapus Subagent",
                    "steps": [
                        {
                            "action": "open_confirm",
                            "selector": 'button:has(:text-is("delete"))',
                            "title": "Buka konfirmasi penghapusan subagent",
                            "description": "Tekan ikon hapus hingga dialog konfirmasi ditampilkan.",
                        }
                    ],
                }
            ],
        }
        validated = validate_module_dict(plan)
        self.assertEqual(validated["workflows"][0]["steps"][0]["action"], "open_confirm")

        sanitized = sanitize_elements_for_llm(
            [
                {
                    "tag": "select",
                    "label": "Pilih Model",
                    "options": ["qwen-3.8", "deepseek-v4"],
                    "selector": "name:model",
                    "type": "",
                }
            ]
        )
        self.assertEqual(sanitized[0]["text"], "Pilih Model")
        self.assertEqual(sanitized[0]["options"], ["qwen-3.8", "deepseek-v4"])


if __name__ == "__main__":
    unittest.main()
