# REVISION_PLAN.md — Audit & Rencana Hardening `manualgen`

## 1. Status Awal Hasil Audit Kode

| Item | Topik | Status Awal | Bukti (File:Baris) | Rencana Tindakan |
| :--- | :--- | :--- | :--- | :--- |
| **P1.1** | `read_only` di level jaringan | `SEBAGIAN` | `config.py:245`, `browser.py:350,370,409-415` | Paksa `read_only=True` untuk `produksi` (hanya bisa dibuka via `--allow-write-in-production`), tambah `auth.allow_write_paths`, blokir `POST/PUT/PATCH/DELETE` via `context.route` di `run_modules` & `explore_and_plan`, tandai `skipped: read_only`. |
| **P1.2** | Denylist aksi berisiko deterministik | `SEBAGIAN` | `browser.py:334,449` | Tambah `safety.risky_keywords` + `allow_risky` per langkah (ditolak di `produksi`), cek teks/`aria-label`/`title`/`value`/`name`/`id` sebelum click/press/submit, ambil screenshot sebelum aksi dan set `risky_stopped`. |
| **P1.3** | Output LLM = input tak tepercaya | `SEBAGIAN` | `config.py:15,331`, `llm.py:161-207` | Buat `validate_module_dict` & `validate_describe_dict` ketat (allowlist aksi tanpa `eval`/JS, domain `goto`, batas langkah/panjang teks/selector, tolak key tak dikenal), retry 1x jika gagal validasi, tambah proteksi prompt injection. |
| **P1.4** | Sanitasi sebelum kirim ke LLM | `SEBAGIAN` | `browser.py:557-582,712-714` | Terapkan `_apply_pii_mask` sebelum screenshot LLM, sanitasi ringkasan DOM (hapus value input, samarkan email/telepon/JWT/NIK-rekening, potong teks), log provider/host & peringatkan jika `produksi` non-localhost. |
| **P1.5** | Bootstrap URL paling aman | `SEBAGIAN` | `cli.py:55-90` | Default `environment: demo`, `safety.read_only: true`, `scope.max_pages: 8`, `scope.allowed_domains: [domain]`. |
| **P1.6** | Builder HTML/PDF aman | `SEBAGIAN` | `builder.py:179-221,292-307` | Whitelist markup aman (`**...**`, `` `...` ``) setelah `html.escape`, matikan JS (`java_script_enabled=False`) & blokir request jaringan eksternal pada `html_to_pdf`. |
| **P1.7** | Parser `.env` | `SUDAH ADA` | `config.py:20-42` | Sudah mendukung `export`, kutip, dan ` #` di luar kutip tanpa menimpa OS env. Tambah unit test lengkap. |
| **P1.8** | Kebocoran rahasia | `SEBAGIAN` | `config.py:293-301`, `browser.py:280,298-302`, `.gitignore:1-3` | Tambah `redact()` di `logger.py` & pakai di logger/error/diagnostik; set permission `.auth` (`0700`) & state file (`0600`). |
| **P1.9** | Login SSO / multi-domain | `BELUM ADA` | `config.py:141-143`, `browser.py:61-65` | Tambah `scope.allowed_domains` & `auth.sso_domains`, terapkan di `context.route` (SSO hanya saat login), log blokir domain 1x per domain. |
| **P2.1** | Perintah `qa` | `BELUM ADA` | — | Tambah `manualgen/qa.py` & subcommand `qa` (deteksi kosong/duplikat/ukuran, loading flag, PII tersisa, gambar hilang, judul/nomor, selector gagal, opsional `--vision`), auto-run di akhir `run`/`auto`. |
| **P2.2** | Lindungi hasil edit manusia | `BELUM ADA` | `cli.py:192-252` | `describe` hanya isi yang kosong kecuali `--overwrite` + buat `*.yaml.bak`; `auto` tidak menimpa modul ada kecuali `--force`; tambah `reviewed` & `document.show_draft_marks`. |
| **P2.3** | Skenario berbasis tujuan | `BELUM ADA` | `config.py`, `llm.py` | Tambah `scenarios:` di `app.yaml` dan teruskan ke prompt `plan_module_from_snapshot`. |
| **P2.4** | Login manual & sesi kedaluwarsa | `BELUM ADA` | `cli.py`, `browser.py` | Tambah `login <target> --manual`, saran saat auto-login gagal 2x, deteksi redirect ke halaman login di tengah `run_modules`. |
| **P2.5** | Idempotensi data demo | `BELUM ADA` | `config.py`, `browser.py` | Tambah `${run_id}` & `${demo_prefix}`, serta `setup:` & `teardown:` per modul (teardown selalu jalan di `finally`). |
| **P2.6** | Edge case web | `BELUM ADA` | `browser.py` | Penanganan dialog, popup/tab baru, iframe, download aman di `output_dir`, lazy-load scroll, sticky header, `dismiss_selectors`, scroll-into-view + retry. |
| **P2.7** | Klien LLM | `SEBAGIAN` | `llm.py:24-33,203,234` | Timeout connect/read, retry backoff+jitter + `Retry-After` (429/5xx/timeout), resize gambar ~1600px, JSON parser toleran + retry 1x, `llm.max_calls` & ringkasan di `log.md`. |
| **P2.8** | Exit code & ringkasan | `BELUM ADA` | `cli.py` | Exit codes `0/1/2/3` dan cetak ringkasan akhir terstruktur. |

## 2. Keputusan Desain & Kompatibilitas
- **Kompatibilitas YAML:** Semua field baru (`allowed_domains`, `sso_domains`, `allow_write_paths`, `risky_keywords`, `allow_risky`, `scenarios`, `reviewed`, `document.show_draft_marks`, `dismiss_selectors`, `llm.max_calls`, `setup`/`teardown` modul) bersifat opsional dengan default aman.
- **Dependensi:** Tidak menambah dependensi eksternal baru; resize gambar di `llm.py` menggunakan utilitas sistem macOS (`sips`) atau fallback aman tanpa library pihak ketiga.
- **Bootstrap URL (`P1.5`):** Default `--env` pada subcommand `auto` tetap dapat di-override pengguna, namun `_bootstrap_app_from_url` tanpa override `--env` akan membuat `environment: demo`, `read_only: true`, `max_pages: 8`, dan `allowed_domains` hanya domain URL tersebut.

## 3. Urutan Pengerjaan
1. P1.7 & P1.8 (`logger.py`, `.auth` permissions, `redact()`, `.env` tests)
2. P1.9 & P1.1 (`allowed_domains`, `sso_domains`, `read_only` network enforcement, `--allow-write-in-production`)
3. P1.2 & P1.3 (Denylist deterministik & schema validator ketat + proteksi prompt injection)
4. P1.4 & P1.5 (Sanitasi DOM/screenshot ke LLM, provider logging, bootstrap aman)
5. P1.6 (Builder HTML/PDF aman dengan JS disabled & network blocked)
6. P2.7 (Hardening klien LLM: retry, backoff, resize gambar, JSON toleran, `max_calls`)
7. P2.3, P2.5, P2.4, P2.6 (`scenarios`, `${run_id}`/`setup`/`teardown`, `login --manual` & expired session, edge cases web)
8. P2.1, P2.2, P2.8 (`qa`, proteksi edit manusia/`reviewed`/`*.yaml.bak`, exit codes `0/1/2/3` & ringkasan)
9. Fixture lokal `tests/fixtures/demo_site/`, seluruh test wajib & smoke test e2e, pembaruan `README.md` dan `.env.example`.
