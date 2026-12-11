# Manual Book Generator (`manualgen`)

Generator manual book otomatis untuk aplikasi web menggunakan **Playwright** (Chromium) dan konfigurasi **YAML**.

## Fitur Utama

- **Terpisah antara konfigurasi dan kode:** URL, akun (password via environment variable), branding, dan skenario modul disimpan di `apps/<nama-app>/`.
- **Aturan keselamatan & keamanan bawaan:**
  - Pembatasan domain ketat (`scope.allowed_domains`) dan dukungan domain login SSO (`auth.sso_domains` khusus saat fase login).
  - Penegakan `safety.read_only` di level jaringan (`context.route` memblokir `POST/PUT/PATCH/DELETE`). Environment `produksi` **selalu memaksa `read_only: true`** kecuali dibuka eksplisit lewat flag CLI `--allow-write-in-production`.
  - Denylist aksi berisiko deterministik (`safety.risky_keywords`) sebelum setiap `click`/`press` — berlaku untuk YAML manusia maupun hasil AI (`allow_risky: true` per langkah hanya diizinkan di luar `produksi`).
  - Validator skema ketat untuk modul YAML/hasil LLM (menolak `eval`/JS mentah, domain asing pada `goto`, key tak dikenal, dan batas panjang/jumlah langkah).
  - Masking/blur otomatis (`mask_selectors`) sebelum screenshot dokumen **maupun** sebelum screenshot dikirim ke LLM, serta sanitasi PII pada ringkasan DOM.
  - `storage_state` disimpan di `.auth/` dengan permission `0700`/`0600` (di luar `output_dir`) dan redaksi otomatis rahasia (`redact()`) pada `log.md`/diagnostik.
  - Render PDF aman dengan JavaScript dimatikan (`java_script_enabled=False`) dan pemblokiran request jaringan eksternal.
- **Kualitas & QA otomatis:**
  - Perintah `qa` (dan dijalankan otomatis di akhir `run`/`auto`) menghasilkan `qa_report.md` untuk mendeteksi screenshot kosong/duplikat, indikasi loading, PII tersisa, judul/nomor langkah bermasalah, dan langkah belum `reviewed`.
  - Proteksi edit manusia: `describe` hanya mengisi field yang kosong (kecuali `--overwrite`) + membuat `*.yaml.bak`; `auto` tidak menimpa modul yang sudah ada (kecuali `--force`); dukungan `reviewed: true|false` dan `document.show_draft_marks`.

> **Peringatan Privasi LLM:** Perintah `auto`, `describe`, dan `qa --vision` mengirimkan ringkasan DOM dan screenshot yang telah disanitasi/di-mask ke provider LLM yang dikonfigurasi (`LLM_PROVIDER`). Untuk data sensitif/lingkungan `produksi`, disarankan menggunakan LLM lokal (mis. Ollama di `http://localhost:11434/v1`).

## Instalasi

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

## Opsi Konfigurasi Baru (`app.yaml` & Modul YAML)

- `scope.allowed_domains`: daftar domain yang diizinkan (default: domain `base_url`).
- `auth.sso_domains`: domain SSO tambahan yang diizinkan hanya selama fase login.
- `auth.allow_write_paths`: path prefix yang diizinkan menerima `POST` saat login meski `read_only` aktif.
- `safety.risky_keywords`: daftar kata kunci tombol/aksi berisiko yang otomatis dihentikan sebelum diklik.
- `safety.dismiss_selectors`: daftar selector banner/cookie yang otomatis ditutup sebelum screenshot.
- `scenarios`: daftar skenario berbasis tujuan (`{name, goal, module?, prerequisites?}`) untuk mengarahkan perencana LLM.
- `document.show_draft_marks`: tampilkan label `Draf` pada langkah dengan `reviewed: false` (default `false`).
- `llm.max_calls` & `llm.timeout_seconds`: batas panggilan LLM per eksekusi dan timeout HTTP.
- `setup:` / `teardown:` pada modul YAML & variabel `${run_id}` / `${demo_prefix}` untuk idempotensi data demo.

## Cara Pakai

1. Salin `apps/example-app` menjadi `apps/<aplikasi-anda>` dan `.env.example` menjadi `.env`.
2. Validasi konfigurasi:
   ```bash
   .venv/bin/python manualgen.py validate apps/<aplikasi-anda>
   ```
3. Login manual (untuk aplikasi dengan OTP / CAPTCHA / 2FA):
   ```bash
   .venv/bin/python manualgen.py login apps/<aplikasi-anda> --manual
   ```
4. Mode AI Otomatis (`auto`) atau Jalankan YAML (`run`):
   ```bash
   .venv/bin/python manualgen.py auto apps/<aplikasi-anda>
   .venv/bin/python manualgen.py auto https://app.example.com --username admin --password-env DEMO_APP_PASSWORD
   .venv/bin/python manualgen.py run apps/<aplikasi-anda>
   ```
5. Periksa kualitas (`qa`), perhalus teks kosong (`describe`), atau rakit ulang offline (`rebuild`):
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
# Manual-Book-Generator
