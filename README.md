# Manual Book Generator (`manualgen`)

Generator manual book otomatis untuk aplikasi web menggunakan **Playwright** (Chromium), **LLM Multimodal**, dan konfigurasi **YAML** — menghasilkan panduan pengguna resmi dalam format **HTML** dan **PDF**.

## Fitur Utama

- **Terpisah antara konfigurasi dan kode:** URL, akun (password via `.env`/environment variable), branding, scope, dan skenario modul disimpan di `apps/<nama-app>/`.
- **1 Konfigurasi AI Universal (`.env`):** Mendukung `openai` (OpenAI, DeepSeek, OpenRouter, Ollama/LM Studio lokal via `LLM_BASE_URL`), `anthropic` (dan endpoint kompatibel), serta `gemini`.
- **Eksplorasi Rekursif & CRUD Komprehensif:**
  - Mendukung `scope.mode: all | selected`, `scope.max_depth` (eksplorasi tab, sub-halaman, modal Create/Edit/Delete), dan `scope.max_subpages`.
  - Aksi `open_confirm` mengklik tombol Simpan/Perbarui/Hapus hingga muncul modal konfirmasi untuk difoto, sambil menahan request mutasi (`POST/PUT/PATCH/DELETE`) dan menutup modal otomatis tanpa mengubah data asli.
  - Otomatis mendeteksi container scrollable internal (`_scroll_container`), menutup modal tertinggal, serta memisahkan menu SPA berbasis `<button>` maupun `<a>`.
- **Gaya Bahasa & Template PDF Resmi:**
  - `tone: resmi` (default) menghasilkan bahasa baku sesuai EYD/PUEBI, sementara `tone: ramah` untuk gaya kasual.
  - PDF A4 resmi dengan sampul full-page, tabel pengendalian/riwayat revisi dokumen, daftar isi hierarkis (`BAB` & sub-bab), caption `Gambar X.Y`, header/footer + `Halaman X dari Y`, logo base64, serta **Lampiran**.
- **Aturan Keselamatan & Keamanan Bawaan:**
  - Pembatasan domain ketat (`scope.allowed_domains`) dan dukungan domain login SSO (`auth.sso_domains`).
  - Penegakan `safety.read_only` di level jaringan (`context.route`). Environment `produksi` **selalu memaksa `read_only: true`** kecuali dibuka eksplisit lewat `--allow-write-in-production`.
  - Denylist aksi berisiko (`safety.risky_keywords`) sebelum setiap `click`/`press`, validator skema ketat (menolak `eval`/JS mentah), serta auto-blur PII (email, telepon, token) + `mask_selectors` sebelum screenshot.
  - `storage_state` disimpan di `.auth/` dengan permission `0700`/`0600` (di luar `output_dir`) dan redaksi otomatis rahasia (`redact()`) pada `log.md`.
  - Render PDF aman dengan JavaScript dimatikan (`java_script_enabled=False`) dan pemblokiran request jaringan eksternal.
- **Kualitas & QA Otomatis:**
  - Perintah `qa` (otomatis di akhir `run`/`auto`) menghasilkan `qa_report.md` untuk mendeteksi screenshot kosong/duplikat, indikasi loading, PII tersisa, judul/nomor bermasalah, dan langkah belum `reviewed`.
  - Proteksi edit manusia: `describe` menyinkronkan perbaikan teks kosong ke `captured.json` **dan** `.yaml` (dengan backup `*.yaml.bak`); `auto` tidak menimpa modul yang sudah ada kecuali dengan `--force`.

> **Peringatan Privasi LLM:** Perintah `auto`, `describe`, dan `qa --vision` mengirimkan ringkasan DOM dan screenshot yang telah disanitasi/di-mask ke provider LLM yang dikonfigurasi (`LLM_PROVIDER`). Untuk data sensitif/lingkungan `produksi`, disarankan menggunakan LLM lokal (mis. Ollama di `http://localhost:11434/v1`).

## Instalasi

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

## Konfigurasi `.env`

Salin `.env.example` menjadi `.env` lalu isi password aplikasi dan 1 set konfigurasi AI universal:

```env
DEMO_APP_PASSWORD="password-aplikasi"

LLM_PROVIDER="openai"          # openai | anthropic | gemini
LLM_BASE_URL=""                # mis. https://api.deepseek.com/v1 | http://localhost:11434/v1
LLM_MODEL="gpt-4o-mini"
LLM_API_KEY=""                 # boleh kosong jika memakai Ollama / LM Studio lokal
```

## Opsi Konfigurasi (`app.yaml` & Modul YAML)

- `tone`: `"resmi"` (default, gaya laporan resmi) atau `"ramah"`.
- `scope.mode`: `"all"` (seluruh menu) atau `"selected"` (modul di `scope.modules`).
- `scope.max_pages`, `scope.max_depth` (default `2`), `scope.max_subpages` (default `8`), `scope.allowed_domains`.
- `auth.sso_domains` & `auth.allow_write_paths`: dukungan SSO & path `POST` saat login.
- `safety.read_only`, `safety.mask_selectors`, `safety.risky_keywords`, `safety.dismiss_selectors`.
- `scenarios`: daftar skenario berbasis tujuan (`{name, goal, module?, prerequisites?}`) untuk mengarahkan AI.
- `document.show_draft_marks`: tampilkan badge `Draf` untuk langkah dengan `reviewed: false`.
- `llm.max_calls` & `llm.timeout_seconds`: batas panggilan LLM dan timeout HTTP.
- `setup:` / `teardown:` pada modul YAML serta variabel `${run_id}` / `${demo_prefix}` untuk data demo.

## Cara Pakai

1. **Validasi konfigurasi:**
   ```bash
   .venv/bin/python manualgen.py validate apps/example-app
   ```
2. **Login manual** (bila aplikasi memakai OTP / CAPTCHA / 2FA):
   ```bash
   .venv/bin/python manualgen.py login apps/<aplikasi-anda> --manual
   ```
3. **Mode AI Otomatis (`auto`)** — bisa lewat URL langsung atau folder `apps/<aplikasi-anda>`:
   ```bash
   .venv/bin/python manualgen.py auto http://localhost:3000/ \
     --username superadmin --password-env DEMO_APP_PASSWORD \
     --headed --force --clean --max-depth 2
   ```
   Opsi berguna: `-m "Modul A" "Modul B"` (modul tertentu), `--allow-write` / `--read-only`, `--no-pdf`.
4. **Jalankan ulang dari YAML yang sudah ada (`run`):**
   ```bash
   .venv/bin/python manualgen.py run apps/<aplikasi-anda> --headed --clean
   ```
5. **Periksa kualitas (`qa`), perhalus teks (`describe`), atau rakit ulang offline (`rebuild`):**
   ```bash
   .venv/bin/python manualgen.py qa apps/<aplikasi-anda>
   .venv/bin/python manualgen.py describe apps/<aplikasi-anda>
   .venv/bin/python manualgen.py rebuild apps/<aplikasi-anda>
   ```

## Exit Code

- `0`: Sukses penuh tanpa error.
- `1`: Ada langkah yang dilewati/gagal atau ditemukan error pada pemeriksaan QA.
- `2`: Error konfigurasi atau validasi skema YAML/LLM.
- `3`: Pelanggaran keamanan fatal (mis. sesi kedaluwarsa/redirect ke login atau pelanggaran domain).
