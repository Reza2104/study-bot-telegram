# Study Bot — Ubah Slide PPT Dosen Jadi Paket Belajar Otomatis via Telegram

**Study Bot** adalah bot Telegram pribadi yang berjalan lokal di laptop Windows dan **100% gratis** (tanpa biaya langganan, tanpa kartu kredit). Cukup kirim file PowerPoint (`.pptx`) dari dosen ke Telegram, lalu dalam ±1–2 menit bot akan mengirim balik paket belajar lengkap berbahasa Indonesia:

1. **Ringkasan Materi (HTML & PDF A4)** — rapi, terstruktur per subtopik, lengkap dengan glosarium istilah teknis, dan enak dibaca di laptop maupun HP tanpa internet.
2. **Flashcard Interaktif (HTML)** — kartu bolak-balik (*flip-card*) yang bisa dibuka offline di browser HP/laptop, lengkap dengan tombol acak dan penanda *"Sudah Hafal"*.
3. **Quiz Poll Telegram (Studi Kasus A–E)** — 8–10 soal pilihan ganda berbasis studi kasus ala uji kompetensi (UKMPPD/profesi) dengan 5 pilihan jawaban setara dan penjelasan langsung di Telegram.
4. **Podcast Audio 2 Suara (MP3)** — obrolan santai-edukatif antara dua pembicara Bahasa Indonesia (Ardi & Gadis) + file skrip dialognya, cocok didengarkan sambil jalan/istirahat.
5. **Membaca Gambar & Diagram (Gemini Vision)** — slide yang berisi peta, grafik, atau infografis ikut dibaca otomatis oleh AI.
6. **Gabung Banyak PPT (`/gabung`)** — bisa menggabungkan 2–5 file `.pptx` sekaligus menjadi satu paket belajar utuh (cocok untuk persiapan UTS/UAS).

> **Untuk siapa repo ini?** Cocok untuk mahasiswa yang ingin belajar lebih cepat dari slide kuliah. Siapa pun tinggal unduh repo ini, klik **`setup.bat`**, masukkan token bot Telegram & API key gratis Google AI Studio milik sendiri, lalu jalankan **`run_bot.bat`**.

Semua hasil juga otomatis tersimpan rapi di folder lokal `data/<mata_kuliah>/<YYYYMMDD-HHMM>_<nama_ppt>/` dan bisa dicek lagi lewat `/riwayat`.

---

## Status Proyek

- [x] **Fase 0 — Persiapan** (`venv`, struktur folder, konfigurasi awal, verifikasi dokumentasi)
- [x] **Fase 1 — Kerangka bot & kunci akses** (`/start`, `/id`, `/bantuan`, logging, `ALLOWED_USER_IDS`)
- [x] **Fase 2 — Ekstraksi PPT** (`pptx_extract.py`, `extracted.md`, validasi upload `.pptx` & ukuran)
- [x] **Fase 3 — Pipeline Gemini → JSON** (`schemas.py`, `prompts.py`, `llm.py`, validasi, retry/backoff, chunking)
- [x] **Fase 4 — Renderer HTML, PDF, Flashcard** (`summary.html.j2`, `flashcards.html.j2`, Edge headless A4 PDF)
- [x] **Fase 5 — Integrasi end-to-end + pengiriman** (`storage.py`, `delivery.py`, `pipeline.py`, tombol inline, lock, quiz poll studi kasus A–E)
- [x] **Fase 6 — Ketahanan & kenyamanan** (error handling lengkap, `/riwayat`, `run_bot.bat`, panduan lengkap)
- [x] **Fase 7 — Podcast (dua suara)** (`edge-tts` Ardi & Gadis, penggabung MP3 murni Python, tombol `[Buat Podcast]`, teruji live)
- [x] **Fase 8.1 — Gemini Vision** *(ekstraksi & kompresi gambar/diagram slide otomatis + input multimodal Gemini; kode & unit test selesai)*
- [x] **Fase 8.2 — Gabungkan Beberapa PPT** *(`/gabung`, `/batal`, gabung 2–5 `.pptx` jadi 1 paket belajar; kode & unit test selesai)*
- [x] **Fase 8.3 — Mode Multi-User** *(allowlist, batas harian per user, `/kuota`, admin exempt, isolasi folder per `user_id`; kode & unit test selesai)*

---

## Prasyarat & Spesifikasi Terverifikasi

Diverifikasi dari dokumentasi resmi per **1 Desember 2026**:

### 1. Lingkungan & Library Python

| Komponen | Versi Terpasang | Catatan |
|---|---|---|
| Python | 3.11+ (lokal: 3.15.2) | Virtual environment di `venv/` |
| `python-telegram-bot` | `22.8` | Async Bot API v20+ (long polling) |
| `google-genai` | `3.6.1` | SDK resmi Google GenAI |
| `python-pptx` | `1.0.2` | Ekstraksi teks, tabel, shape grup, catatan pembicara |
| `pydantic` | `2.14.4` | Validasi skema output JSON dari LLM |
| `Jinja2` | `3.1.6` | Template HTML ringkasan & flashcard |
| `python-dotenv` | `1.2.4` | Memuat konfigurasi dari `.env` |
| `pytest` | `9.2.0` | Unit & integration testing |
| Microsoft Edge | Bawaan Windows | Render HTML → PDF A4 (`--headless=new --print-to-pdf`) |
| `edge-tts` *(Fase 7)* | `7.4.2` | Terpasang; suara `id-ID-ArdiNeural` & `id-ID-GadisNeural` |

### 2. Model Gemini API (Free Tier Google AI Studio)

Nama model **tidak di-hardcode** dan diatur melalui `GEMINI_MODEL` di `.env`:

- **`gemini-3.5-flash-lite`** *(default aktif & stabil)* — model Flash ringan di free tier dengan respons cepat dan stabil.
- **`gemini-3.8-flash`** / **`gemini-3.6-flash`** — model Flash utama di free tier (kadang mengalami lonjakan permintaan `503 UNAVAILABLE` pada jam sibuk).
- **`gemini-3.1-flash-lite`** — alternatif ringan lain di free tier.

> Ketersediaan dan batas kuota gratis (RPM/TPM/RPD) dikelola per proyek di Google AI Studio. Jika suatu model sedang sibuk atau berubah nama, cukup ubah nilai `GEMINI_MODEL` di `.env` lalu restart bot.

### 3. Batasan Resmi Telegram Bot API

- **Unduh file (`getFile`):** maksimal **20 MB** (file `.pptx` > 20 MB ditolak otomatis dengan pesan jelas).
- **Unggah file (`sendDocument` / `sendAudio`):** maksimal **50 MB**.
- **Quiz Poll (`sendPoll`, tipe `quiz`):**
  - Pertanyaan: 1–300 karakter
  - Setiap opsi jawaban (A–E): 1–100 karakter
  - Penjelasan (`explanation`): maksimal 200 karakter

---

## Struktur Proyek

```text
studyAPP/
├─ PRD_StudyBot.md          # Spesifikasi lengkap proyek
├─ README.md                # Dokumentasi & panduan pemakaian
├─ requirements.txt         # Dependensi Python
├─ .env.example             # Template variabel lingkungan (tanpa rahasia)
├─ .gitignore               # Mengabaikan .env, data/, logs/, venv/
├─ setup.bat                # Setup otomatis 1-klik (venv + pip install + salin .env)
├─ run_bot.bat              # Menjalankan bot dengan auto-restart otomatis
├─ app/
│  ├─ __init__.py
│  ├─ main.py               # Entry point bot & setup logging
│  ├─ config.py             # Pemuatan & validasi .env
│  ├─ auth.py               # Kontrol akses tunggal (ALLOWED_USER_IDS)
│  ├─ handlers.py           # /start, /bantuan, /riwayat, /id, upload, tombol
│  ├─ pipeline.py           # Orkestrasi end-to-end + lock 1 proses
│  ├─ pptx_extract.py       # Ekstraksi slide, tabel, shape grup, notes
│  ├─ prompts.py            # Konstanta prompt Gemini (anti-halusinasi, UKMPPD A-E)
│  ├─ llm.py                # Klien Gemini, JSON mode, retry/backoff, chunking
│  ├─ schemas.py            # Model Pydantic + validator ketat
│  ├─ render_html.py        # Renderer ringkasan HTML mandiri
│  ├─ render_pdf.py         # Renderer PDF A4 (Edge/Chrome headless)
│  ├─ render_flashcards.py  # Renderer flashcard HTML interaktif
│  ├─ delivery.py           # Kirim dokumen, quiz poll, & podcast audio
│  ├─ storage.py            # Struktur folder data/ & pembaca riwayat
│  ├─ tts.py                # Antarmuka TTS modular (edge-tts & gTTS fallback)
│  └─ podcast.py            # Generator skrip dialog & penggabung MP3 murni Python
├─ templates/
│  ├─ summary.html.j2
│  └─ flashcards.html.j2
├─ tests/
│  ├─ fixtures/             # Generator & sample_lecture.pptx
│  └─ test_phase*.py        # Suite unit test per fase
├─ data/                    # Hasil paket belajar tersimpan lokal (gitignored)
└─ logs/                    # Log aplikasi logs/bot.log (gitignored)
```

---

## Instalasi & Pengaturan Awal (Windows)

### Cara Cepat (1-Klik — Disarankan)
1. Pastikan **Python 3.11+** sudah terpasang di Windows *(centang "Add python.exe to PATH" saat install Python)*.
2. Download repo ini (**Code → Download ZIP** lalu ekstrak, atau `git clone`).
3. Klik dua kali **`setup.bat`** — otomatis membuat `venv`, memasang semua library (termasuk `edge-tts`), dan menyalin `.env.example` menjadi `.env`.
4. Buat akun/kunci gratis milikmu sendiri (tanpa kartu kredit):
   - **Bot Telegram:** chat ke `@BotFather` di Telegram → kirim `/newbot` → salin **Token Bot**.
   - **Gemini API Key:** buka `https://aistudio.google.com/` → **Get API key** → **Create API key** (paket Free Tier).
5. Buka file `.env` (pakai Notepad) lalu isi:
   ```env
   TELEGRAM_BOT_TOKEN=tempel_token_bot_kamu
   ALLOWED_USER_IDS=
   GEMINI_API_KEY=tempel_api_key_ai_studio_kamu
   GEMINI_MODEL=gemini-3.5-flash-lite
   ```
6. Klik dua kali **`run_bot.bat`** → buka bot-mu di Telegram → kirim **`/id`** → salin angka ID yang muncul ke `ALLOWED_USER_IDS=` di `.env` → tutup lalu jalankan lagi `run_bot.bat`. Selesai!

### Cara Manual (PowerShell)
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

> **Peringatan Keamanan:** Jangan pernah membagikan file `.env` atau menaruh token/API key di kode, log, maupun git. Setiap pengguna yang menjalankan bot di laptop sendiri wajib membuat bot `@BotFather` dan Gemini API key sendiri agar tidak terjadi konflik *long polling* Telegram.

---

## Cara Menjalankan Bot

### Opsi 1 — Klik Dua Kali (Disarankan untuk Pemakaian Harian)
Klik dua kali file **`run_bot.bat`** di folder proyek.
- Bot akan berjalan langsung dengan dukungan UTF-8.
- Jika bot tiba-tiba crash (misalnya koneksi putus sesaat), script akan menunggu **5 detik** lalu **menyalakan bot ulang secara otomatis**.
- Tekan `Ctrl+C` (atau tutup jendela Command Prompt) untuk menghentikan bot.

### Opsi 2 — Menjalankan Manual via PowerShell
```powershell
.\venv\Scripts\python.exe -m app.main
```

### Perintah di Telegram
- `/start` — sapaan dan cara pakai singkat
- `/gabung [Mata Kuliah]` — mulai mode gabung 2–5 file `.pptx` menjadi 1 paket belajar
- `/batal` — batalkan mode `/gabung` yang aktif
- `/riwayat` — daftar 10 materi terakhir yang tersimpan di `data/`
- `/kuota` — cek sisa batas pemakaian harian
- `/bantuan` — panduan lengkap dan ketentuan file
- `/id` — melihat ID Telegram pengirim (boleh dipakai siapa saja, hanya menampilkan ID)

### Mengaktifkan Mode Multi-User (Opsional)
Saat ini bot berjalan dalam mode pribadi (tanpa batas harian, folder `data/<mata_kuliah>/...`). Jika suatu saat ingin dipakai bersama teman sekelas, cukup ubah di `.env`:
```env
ALLOWED_USER_IDS=123456789,987654321,111222333
ADMIN_USER_IDS=123456789
DAILY_LIMIT_PER_USER=3
PER_USER_STORAGE=true
```
Admin tetap bebas batas harian, sedangkan user lain dibatasi maksimal 3 materi/hari dan penyimpanan/riwayat terpisah di `data/<user_id>/<mata_kuliah>/...`.

### Cara Memproses PPT Dosen
1. Kirim file **`.pptx`** ke bot (tambahkan **caption** sebagai nama mata kuliah, misalnya `Farmasi Bencana`; tanpa caption otomatis masuk ke `Umum`).
2. Pilih format ringkasan lewat tombol **`[HTML]`**, **`[PDF]`**, atau **`[Keduanya]`**.
3. Tunggu ±1–2 menit; bot mengirim ringkasan, flashcard HTML, dan quiz poll A–E, sekaligus menyimpan semuanya di `data/<mata_kuliah>/<YYYYMMDD-HHMM>_<nama_ppt>/`.

---

## Menjaga Laptop Tetap Menyala Saat Bot Dipakai

Karena bot berjalan lokal di laptop (tanpa server cloud), bot akan ikut offline jika laptop masuk mode *Sleep* atau mati:

1. Buka **Settings → System → Power & battery** (Windows 11) atau **Settings → System → Power & sleep** (Windows 10).
2. Pada bagian **Screen and sleep**:
   - **When plugged in, turn off my screen after:** boleh tetap 5–15 menit (layar mati tidak mematikan bot).
   - **When plugged in, put my device to sleep after:** ubah ke **`Never`** saat sedang memakai bot.
3. *(Opsional)* Jika ingin menutup layar laptop sambil bot tetap menyala: buka **Control Panel → Power Options → Choose what closing the lid does** → ubah **Plugged in** menjadi **`Do nothing`**.
4. Pastikan laptop tersambung ke charger dan jaringan internet yang tidak memblokir SSL Telegram/Google API.

### Catatan Koneksi Jaringan (Wi-Fi Kampus/Kantor)
Beberapa Wi-Fi kampus/kantor memakai firewall **SSL Deep Inspection** (seperti Fortinet) yang mengganti sertifikat HTTPS `api.telegram.org` dan `generativelanguage.googleapis.com`. Jika muncul error `CERTIFICATE_VERIFY_FAILED` di `logs/bot.log`, gunakan **hotspot HP atau Wi-Fi pribadi** saat menjalankan bot (atau pasang sertifikat CA resmi dari admin jaringan ke Windows).

---

## Pemeliharaan, Update Dependensi & Pengujian

### Update Dependensi
```powershell
.\venv\Scripts\python.exe -m pip install --upgrade pip
.\venv\Scripts\python.exe -m pip install --upgrade -r requirements.txt
```
Setelah update, jalankan seluruh unit test untuk memastikan semuanya tetap kompatibel.

### Menjalankan Unit Test (`pytest`)
```powershell
.\venv\Scripts\python.exe -m pytest -v
```

### Memeriksa Log Error
Semua detail teknis dicatat di **`logs/bot.log`** (rotasi otomatis 5 MB × 3 file; token bot dan API key tidak pernah ditulis ke log).

---

## Peringatan Privasi & Akurasi

- **Privasi Data (Gemini Free Tier):** Pada paket gratis Google AI Studio, teks materi yang dikirim ke Gemini API dapat digunakan oleh Google untuk meninjau dan meningkatkan produk/model mereka. Hindari mengunggah dokumen rahasia, data pasien asli, atau informasi pribadi sensitif.
- **Akurasi Materi AI:** Ringkasan, flashcard, dan soal kuis disusun oleh AI. Walaupun prompt membatasi ketat agar hanya mengambil dari isi slide dan menandai tambahan dengan `(tambahan)`, tetap cocokkan angka, dosis, rumus, dan definisi penting ke slide dosen asli.
