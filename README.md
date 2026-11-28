# Shopee Affiliate Automation (5 Accounts: Threads + TikTok via GeeLark)

Pipeline otomasi affiliate Shopee untuk 5 akun Threads & TikTok menggunakan:
- **Shopee Affiliate Open API (GraphQL + SHA256)** untuk riset produk (`productOfferV2`) & pembuatan short link bertag `subIds` (`generateShortLink`).
- **SQLite Deduplication & Bio-Link Tracker (`affiliate_tracker.db`)** agar setiap akun tidak pernah memposting produk yang sama dua kali dan otomatis menghasilkan nomor urut `#1, #2, #3...` untuk CTA bio TikTok.
- **OpenAI-Compatible LLM Copywriter** (Gemini / Groq / OpenRouter / OpenAI) yang menghasilkan copywriting santai bahasa Indonesia (`threads_post`, `threads_reply`, `tiktok_caption`, `tiktok_overlay`) dengan proteksi otomatis agar kata `"Shopee"` tidak pernah bocor ke caption/overlay TikTok.
- **Edge-TTS + FFmpeg 9:16 Video Generator** dengan text overlay wrapped di TikTok safe zone (`y=h*0.18`), voiceover neural bahasa Indonesia per akun (`id-ID-GadisNeural` / `id-ID-ArdiNeural`), optional BGM ducking (15%), random crop/speed jitter, dan strip metadata EXIF.
- **GeeLark OpenAPI Client** yang sudah disesuaikan dengan endpoint resmi [GeeLark/geelark-openapi](https://github.com/GeeLark/geelark-openapi):
  - `POST /open/v1/upload/getUrl` + `PUT uploadUrl` (temporary media upload)
  - `POST /open/v1/rpa/task/threadsImage` (Threads image + caption max 500 chars)
  - `POST /open/v1/task/add` (`taskType: 1` TikTok video, `taskType: 2` TikTok warmup)
  - `POST /open/v1/phone/list` (discover `geelark_env_id`)
  - Mendukung **Token Mode** (`Authorization: Bearer`) dan **Key Mode** (`appId` + `traceId` + `ts` + `nonce` + `sign`).
- **Static Link-in-Bio Page (`bio-site/index.html`)** siap deploy gratis ke Cloudflare Pages / Vercel.

## Setup Cepat

1. **Aktifkan virtual environment & install dependensi** (di Windows sudah terpasang di `.venv`, termasuk `ffmpeg` + `ffprobe` via `static-ffmpeg`):
   ```powershell
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
2. **Buat `.env`** dari template:
   ```powershell
   Copy-Item .env.example .env
   ```
   Isi minimal:
   - `SHOPEE_APP_ID`, `SHOPEE_SECRET`
   - `GEELARK_API_TOKEN` (Token mode) **atau** `GEELARK_APP_ID` + `GEELARK_API_KEY` (Key mode)
   - `LLM_API_KEY` (opsional jika ingin copy LLM; jika kosong bisa pakai `--fallback-copy`)
3. **Isi `geelark_env_id` pada `accounts.json`**:
   Jalankan helper untuk melihat ID cloud phone GeeLark kamu:
   ```powershell
   .\.venv\Scripts\python.exe pipeline.py list-phones
   ```
   Salin nilai `id` masing-masing cloud phone ke `accounts.json`.

## Perintah CLI

```powershell
# 1. Cek render video 9:16 + Edge-TTS voiceover secara lokal (tanpa API key)
.\.venv\Scripts\python.exe pipeline.py test-media

# 2. Simulasi full pipeline 5 akun tanpa kirim ke Shopee/GeeLark
.\.venv\Scripts\python.exe pipeline.py run --dry-run

# 3. Jalankan 1 akun live
.\.venv\Scripts\python.exe pipeline.py run --account acc01

# 4. Jalankan semua 5 akun live (dengan stagger random antar akun)
.\.venv\Scripts\python.exe pipeline.py run

# 5. Export Link-in-Bio JSON ke bio-site/data/
.\.venv\Scripts\python.exe pipeline.py export-bio

# 6. Jadwalkan TikTok warmup 10 menit untuk akun baru
.\.venv\Scripts\python.exe pipeline.py warmup --duration 10

# 7. Lihat ringkasan posting & nomor bio terakhir tiap akun
.\.venv\Scripts\python.exe pipeline.py status
```

## Penjadwalan Otomatis

### Linux / VPS (cron 2x sehari WIB)
```cron
30 11 * * * /path/to/.venv/bin/python /path/to/pipeline.py run >> /var/log/shopee_aff.log 2>&1
15 19 * * * /path/to/.venv/bin/python /path/to/pipeline.py run >> /var/log/shopee_aff.log 2>&1
```

### Windows Task Scheduler (Background tanpa popup)
Gunakan `pythonw.exe` dari `.venv\Scripts\pythonw.exe` dengan argumen `D:\Users\stefa\Project\shopee-affiliate-automation\pipeline.py run` pada jam 11:30 dan 19:15.

## Deploy Bio-Link Page (`bio-site/`)
Deploy folder `bio-site/` ke Cloudflare Pages atau Vercel. Setiap akun bisa pakai URL:
- `https://domain-kamu.pages.dev/?acc=acc01-home`
- `https://domain-kamu.pages.dev/?acc=acc02-home`
- dst.

## Menjalankan Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
