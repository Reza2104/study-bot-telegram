# PRD: Study Bot — PPT Dosen → Paket Belajar via Telegram

> Dokumen ini ditulis untuk dibaca dan dieksekusi oleh AI agent (Antigravity CLI).
> Letakkan file ini di `C:\Users\eng\Documents\REZA\Project\studyAPP\PRD_StudyBot.md`.

---

## 0. Instruksi untuk Agen (BACA DULU)

1. Kerjakan **per fase** sesuai Bagian 11. Jangan lompat fase. Setelah tiap fase, jalankan pengujian fase itu dan centang checklist-nya sebelum lanjut.
2. **Verifikasi dulu** versi library, nama model Gemini, dan API terbaru dari dokumentasi resmi sebelum menulis kode. Informasi di dokumen ini bisa sudah usang (terutama nama model Gemini, limit Telegram, status `edge-tts`).
3. **Semua harus gratis.** Dilarang memakai layanan berbayar atau yang butuh kartu kredit. Kalau ada langkah yang ternyata berbayar, berhenti dan tanyakan ke pemilik.
4. Jangan pernah menaruh token/API key di kode atau di git. Semua rahasia lewat `.env`.
5. Semua teks yang dilihat pengguna (pesan bot, hasil ringkasan, flashcard, podcast) dalam **Bahasa Indonesia**. Kode, nama variabel, dan komentar boleh Bahasa Inggris.
6. Target OS: **Windows** (laptop pemilik). Pakai `pathlib`, jangan hardcode separator path, jangan andalkan perintah khusus Linux.
7. Kalau menemukan ambiguitas atau perlu menyimpang dari PRD, **tanyakan ke pemilik** dulu; jangan menebak untuk keputusan besar.
8. Kerjakan langkah manual yang hanya bisa dilakukan manusia (Bagian 11, Fase 0) dengan cara memberi instruksi jelas ke pemilik, lalu tunggu konfirmasi.

---

## 1. Ringkasan Produk

Bot Telegram pribadi. Pemilik mengirim file PowerPoint (`.pptx`) dari dosen. Bot mengekstrak isinya, mengolahnya dengan Gemini, lalu mengirim balik **paket belajar**:

| Output | Keterangan | Fase |
|---|---|---|
| Ringkasan materi | Format dipilih pemilik: **HTML** (enak di laptop), **PDF** (enak di HP), atau keduanya | 1 |
| Flashcard | **HTML flip-card** + **quiz poll** bawaan Telegram | 1 |
| Podcast audio | Dialog dua suara (cowok/cewek), file mp3 | 2 |

Pengguna: **hanya pemilik** (saat ini). Arsitektur harus mudah diubah jadi multi-user nanti (lihat Bagian 8).

## 2. Tujuan & Bukan Tujuan

**Tujuan**
- Upload satu PPT → dapat ringkasan + flashcard (dan nanti podcast) dalam 1–2 menit.
- 100% gratis, berjalan di laptop pemilik.
- Hasil tersimpan rapi per mata kuliah di folder lokal, bisa dibuka lagi.
- Sederhana, mudah dirawat, mudah diperluas.

**Bukan tujuan (untuk sekarang)**
- Melayani teman sekelas / banyak pengguna.
- Hosting cloud, domain, webhook.
- Membaca isi gambar/diagram di slide (opsional Fase 3).
- Menggabungkan beberapa PPT menjadi satu hasil (satu PPT = satu hasil).
- Mendukung format `.ppt` lama, PDF, atau `.docx` (hanya `.pptx`).

## 3. Batasan (Constraints)

- **Gratis total.** Gemini lewat **API key gratis dari Google AI Studio** (BUKAN memakai langganan/login akun pemilik).
- Bot berjalan dengan **long polling** di laptop pemilik (tidak perlu server publik).
- Telegram Bot API: bot biasanya hanya bisa **mengunduh file sampai ±20 MB** dan **mengunggah sampai ±50 MB**. Verifikasi angka terbaru di dokumentasi Telegram. PPT > batas unduh harus ditolak dengan pesan jelas.
- Kuota gratis Gemini terbatas per menit dan per hari: sediakan penanganan error rate limit (retry dengan backoff + pesan ramah).
- Data materi dikirim ke Gemini (free tier dapat dipakai Google untuk memperbaiki produknya). Cukup dicatat di README sebagai peringatan privasi.

## 4. Tech Stack (usulan, verifikasi dulu)

| Kebutuhan | Pilihan | Catatan |
|---|---|---|
| Bahasa | Python 3.11+ | venv di folder proyek |
| Bot Telegram | `python-telegram-bot` (v20+, async) | alternatif: `aiogram` |
| LLM | SDK Google GenAI resmi (`google-genai`) | model Flash-class; nama model **dari env**, jangan hardcode |
| Baca PPT | `python-pptx` | teks, tabel, shape grup, catatan pembicara |
| Validasi data | `pydantic` | validasi JSON dari LLM |
| Template HTML | `Jinja2` | ringkasan & flashcard |
| HTML → PDF | `playwright` (Chromium) `page.pdf()` | alternatif tanpa dependensi: Microsoft Edge headless `--print-to-pdf` (Edge sudah ada di Windows). Hindari WeasyPrint (ribet di Windows) |
| Config | `python-dotenv` | |
| TTS (Fase 2) | `edge-tts` | suara `id-ID-ArdiNeural` & `id-ID-GadisNeural`; library tidak resmi, buat modul TTS yang bisa diganti |
| Gabung audio (Fase 2) | `pydub` + `ffmpeg` (install gratis via winget) atau konkatenasi sederhana | pilih yang paling stabil |
| Test | `pytest` | |

## 5. Alur Pengguna

1. Pemilik mengirim file `.pptx` ke bot. **Caption** (opsional) = nama mata kuliah, mis. `Mekatronika`. Tanpa caption → mata kuliah `Umum`.
2. Bot membalas: *"Materi diterima. Mau ringkasan dalam format apa?"* dengan tombol inline: **[HTML] [PDF] [Keduanya]**.
3. Pemilik menekan tombol. Bot mengirim/menyunting satu pesan status: *"Membaca slide… → Menganalisis dengan AI… → Membuat file…"*.
4. Bot mengirim: (a) file ringkasan sesuai pilihan, (b) file flashcard HTML, (c) quiz poll (maks. 10 per materi, jeda ±1 detik antar poll).
5. (Fase 2) Bot menawarkan tombol **[Buat Podcast]**; bila ditekan, bot mengirim mp3 + skrip dialog.
6. Semua hasil juga tersimpan di folder lokal (Bagian 9).

**Perintah:** `/start` (sapaan + cara pakai), `/id` (membalas ID Telegram pengirim, boleh untuk siapa saja, hanya menampilkan ID), `/bantuan`, `/riwayat` (daftar 10 materi terakhir; opsional di Fase 1).

## 6. Requirements Fungsional

**Akses**
- FR-01: Semua handler selain `/id` hanya merespons user yang ID-nya ada di `ALLOWED_USER_IDS`. User lain mendapat satu pesan sopan atau diabaikan.
- FR-02: Logika izin ada di satu modul (`auth.py`) agar nanti mudah diganti ke allowlist/rate limit.

**Penerimaan file**
- FR-03: Terima dokumen berekstensi `.pptx`. Tolak `.ppt`/lainnya dengan pesan jelas (mis. "Simpan dulu sebagai .pptx").
- FR-04: Tolak file melebihi batas unduh Telegram dengan pesan jelas.
- FR-05: Satu proses pada satu waktu (lock sederhana). Jika sedang memproses, balas "Masih memproses materi sebelumnya".

**Ekstraksi PPT**
- FR-06: Ekstrak per slide: nomor, judul, teks semua shape (termasuk shape dalam grup), isi tabel, catatan pembicara. Urutan membaca mengikuti urutan slide.
- FR-07: Slide yang hampir tanpa teks ditandai `[slide ini kebanyakan gambar/diagram]` dan dicatat; jumlahnya dilaporkan ke pemilik di pesan akhir.
- FR-08: Hasil ekstraksi disimpan juga sebagai `extracted.md` (untuk debugging).

**Pengolahan AI**
- FR-09: Satu panggilan Gemini utama menghasilkan **JSON terstruktur** sesuai skema Bagian 7 (ringkasan + glosarium + flashcard + quiz). Gunakan structured output/JSON mode bila tersedia, lalu validasi dengan pydantic.
- FR-10: Jika JSON tidak valid / terpotong → retry maksimal 2 kali; jika masih gagal, pecah menjadi beberapa panggilan (ringkasan terpisah dari flashcard/quiz) atau potong materi per kelompok slide.
- FR-11: Penanganan rate limit/kuota: retry dengan exponential backoff; jika tetap gagal, beri pesan: kuota habis, coba lagi nanti.
- FR-12: Prompt wajib melarang mengarang. Isi hanya dari materi; tambahan dari luar materi harus ditandai "(tambahan)". Istilah teknis Inggris boleh dipertahankan.

**Output**
- FR-13: Ringkasan HTML: satu file mandiri (CSS inline, tanpa CDN), responsif, rapi saat dicetak.
- FR-14: Ringkasan PDF: dihasilkan dari HTML yang sama; ukuran A4; font terbaca; tidak ada teks terpotong.
- FR-15: Flashcard HTML: satu file mandiri, kartu bisa dibalik (klik/ketuk, tombol spasi), navigasi sebelumnya/berikutnya (juga panah keyboard), tombol acak, penanda "sudah hafal" (disimpan di `localStorage`), penghitung progres.
- FR-16: Quiz poll Telegram bertipe **quiz** (jawaban benar + penjelasan). Patuhi batas panjang Telegram (verifikasi angka terbaru: pertanyaan ±300 karakter, opsi ±100, penjelasan ±200). Potong dengan rapi bila melebihi.
- FR-17: Nama file output informatif: `<MataKuliah>_<NamaPPT>_ringkasan.html|pdf`, `..._flashcard.html`.

**Penyimpanan**
- FR-18: Simpan semua hasil di `data/<mata_kuliah>/<YYYYMMDD-HHMM>_<nama_ppt>/` berisi PPT asli, `extracted.md`, `result.json`, ringkasan (HTML/PDF sesuai pilihan), `flashcard.html`, (Fase 2) `podcast.mp3` dan `podcast_script.md`.
- FR-19: Nama folder disanitasi (karakter terlarang Windows dibuang/diganti).

**Ketahanan**
- FR-20: Semua error ditangkap; pemilik mendapat pesan ramah berbahasa Indonesia, detail teknis masuk log (`logs/bot.log`).
- FR-21: Bot tidak boleh crash karena satu file bermasalah.

**Podcast (Fase 2)**
- FR-22: Panggilan Gemini kedua menghasilkan skrip dialog JSON `[{speaker: "A"|"B", text: "..."}]` bergaya santai-edukatif, Bahasa Indonesia, durasi target ±5–8 menit (nilai bisa diatur di config), mencakup poin penting materi, tanpa mengarang.
- FR-23: Speaker A = `id-ID-ArdiNeural`, B = `id-ID-GadisNeural`. Gabungkan jadi satu mp3 dengan jeda pendek antar baris.
- FR-24: Kirim lewat `send_audio` dengan judul, plus simpan skrip. Jika ukuran > batas unggah, kirim sebagai beberapa bagian atau turunkan bitrate.
- FR-25: Modul TTS dibungkus antarmuka sederhana (`synthesize(text, voice) -> bytes`) supaya bisa diganti ke gTTS/Piper bila `edge-tts` rusak.

## 7. Skema Data (hasil LLM)

```json
{
  "judul_materi": "string",
  "ringkasan": {
    "gambaran_umum": "string (2-4 kalimat)",
    "bagian": [
      {
        "judul": "string",
        "poin_penting": ["string"],
        "penjelasan": "string (paragraf singkat)"
      }
    ],
    "kesimpulan": "string"
  },
  "glosarium": [{"istilah": "string", "arti": "string"}],
  "flashcard": [{"pertanyaan": "string", "jawaban": "string"}],
  "quiz": [
    {
      "pertanyaan": "string",
      "opsi": ["string", "string", "string", "string"],
      "index_benar": 0,
      "penjelasan": "string (maks ~180 karakter)"
    }
  ]
}
```

Aturan: flashcard 15–30 kartu (menyesuaikan panjang materi), quiz 8–10 soal, jawaban benar harus tersebar (jangan selalu opsi A), tidak ada opsi duplikat. Validasi dengan pydantic; tolak dan retry jika melanggar.

## 8. Rancangan Arsitektur

```
Telegram ──(long polling)──► handlers.py
                               │ cek auth.py (ALLOWED_USER_IDS)
                               ▼
                        pipeline (async):
   download .pptx ─► pptx_extract.py ─► llm.py (Gemini, JSON) ─► schemas.py (validasi)
                                                         │
                         ┌───────────────┬───────────────┴──────────────┐
                         ▼               ▼                              ▼
                 render_html.py   render_pdf.py                render_flashcards.py
                         └───────────────┴───────────┬──────────────────┘
                                                     ▼
                               storage.py (simpan lokal) ─► delivery.py (kirim ke Telegram)
```

**Struktur folder**

```
studyAPP/
├─ PRD_StudyBot.md
├─ README.md
├─ requirements.txt
├─ .env.example
├─ .gitignore              # .env, data/, logs/, venv/
├─ run_bot.bat             # start + auto-restart bila crash
├─ app/
│  ├─ __init__.py
│  ├─ main.py              # entry point, daftar handler
│  ├─ config.py            # baca .env, validasi saat start
│  ├─ auth.py              # is_allowed(user_id) -> bool
│  ├─ handlers.py          # /start, /id, /bantuan, upload, tombol
│  ├─ pipeline.py          # orkestrasi alur end-to-end
│  ├─ pptx_extract.py
│  ├─ prompts.py           # semua prompt (terpisah dari logika)
│  ├─ llm.py               # klien Gemini, retry/backoff, JSON mode
│  ├─ schemas.py           # model pydantic
│  ├─ render_html.py
│  ├─ render_pdf.py
│  ├─ render_flashcards.py
│  ├─ delivery.py          # kirim dokumen, poll, audio
│  ├─ storage.py           # struktur folder data/
│  ├─ tts.py               # (Fase 2) antarmuka TTS + edge-tts
│  └─ podcast.py           # (Fase 2) skrip dialog + gabung audio
├─ templates/
│  ├─ summary.html.j2
│  └─ flashcards.html.j2
├─ tests/
│  ├─ fixtures/            # PPTX contoh (dibuat via python-pptx)
│  └─ test_*.py
├─ data/                   # hasil (gitignored)
└─ logs/                   # log (gitignored)
```

**Agar mudah jadi multi-user nanti:** `auth.py` menjadi satu-satunya tempat keputusan izin; `storage.py` menerima `user_id` dan menaruh data di `data/<user_id>/<mata_kuliah>/...` (saat ini hanya satu user); batas harian bisa ditambah sebagai fungsi di `auth.py`/`pipeline.py` tanpa mengubah modul lain.

## 9. Konfigurasi (`.env`)

```
TELEGRAM_BOT_TOKEN=
ALLOWED_USER_IDS=123456789          # pisahkan dengan koma bila lebih dari satu
GEMINI_API_KEY=
GEMINI_MODEL=                       # isi nama model Flash-class terbaru yang tersedia di free tier AI Studio
DATA_DIR=./data
MAX_QUIZ_POLLS=10
PODCAST_TARGET_MINUTES=6            # Fase 2
```

`config.py` harus gagal cepat dengan pesan jelas bila ada variabel wajib yang kosong. `.env.example` berisi nama variabel tanpa nilai.

## 10. Desain Prompt (ringkas)

- **Peran:** asisten belajar untuk mahasiswa teknik; menjelaskan dengan bahasa Indonesia yang jelas dan ringkas.
- **Aturan keras:** hanya gunakan isi materi; jangan mengarang angka/definisi; tambahan dari luar materi diberi tanda "(tambahan)"; pertahankan istilah teknis berbahasa Inggris dan beri arti di glosarium.
- **Format:** output HANYA JSON sesuai skema (tanpa markdown, tanpa teks lain).
- **Kualitas flashcard:** satu konsep per kartu, pertanyaan spesifik, jawaban singkat (maks. ±2 kalimat).
- **Kualitas quiz:** pengecoh masuk akal, tidak ada "semua jawaban benar", jawaban benar menyebar.
- Semua prompt disimpan di `prompts.py` sebagai konstanta supaya mudah disetel tanpa menyentuh logika.

---

## 11. Rencana Eksekusi Bertahap (Step-by-Step)

### Fase 0 — Persiapan (sebagian manual oleh pemilik)

- [ ] **(Pemilik)** Buka Telegram, chat dengan `@BotFather`, kirim `/newbot`, ikuti instruksi, simpan **token bot**.
- [ ] **(Pemilik)** Buat **API key gratis** di Google AI Studio, simpan.
- [ ] Agen: cek Python 3.11+ terpasang; buat venv: `python -m venv venv`, aktifkan, upgrade pip.
- [ ] Agen: buat struktur folder (Bagian 8), `.gitignore`, `.env.example`, `requirements.txt` awal, `README.md` kerangka.
- [ ] **(Pemilik)** Salin `.env.example` menjadi `.env`, isi token dan API key. `ALLOWED_USER_IDS` diisi setelah Fase 1 (lewat perintah `/id`).
- [ ] Agen: verifikasi versi terbaru library dan nama model Gemini (Bagian 0 poin 2), catat hasilnya di README.

**Selesai bila:** venv aktif, dependensi terpasang, `.env` terisi, `python -c "import telegram, pptx, pydantic"` sukses.

### Fase 1 — Kerangka bot & kunci akses

- [ ] `config.py`: baca & validasi `.env`.
- [ ] `auth.py`: `is_allowed(user_id)`.
- [ ] `main.py` + `handlers.py`: `/start`, `/id`, `/bantuan`; logging ke `logs/bot.log` dan konsol.
- [ ] Jalankan bot, **(Pemilik)** kirim `/id`, isi `ALLOWED_USER_IDS` di `.env`, restart.
- [ ] Uji: dari akun pemilik semua perintah jalan; akun lain tidak bisa memakai bot (kecuali `/id`).

**Selesai bila:** bot online, akses terkunci ke pemilik.

### Fase 2 — Ekstraksi PPT

- [ ] `pptx_extract.py`: ekstrak judul, teks, tabel, shape grup, catatan per slide; tandai slide minim teks.
- [ ] Hasilkan `extracted.md`.
- [ ] Handler upload: validasi ekstensi `.pptx` dan ukuran, unduh file ke folder kerja sementara.
- [ ] Tes unit dengan PPTX contoh yang dibuat via `python-pptx` (ada tabel, shape grup, notes, slide kosong).
- [ ] Uji manual dengan 1–2 PPT dosen sungguhan; bot membalas jumlah slide dan jumlah slide minim teks.

**Selesai bila:** `extracted.md` akurat untuk PPT nyata dan bot menolak `.ppt` dengan pesan jelas.

### Fase 3 — Pipeline Gemini → JSON

- [ ] `schemas.py`: model pydantic sesuai Bagian 7 beserta validator (jumlah opsi 4, `index_benar` valid, tidak duplikat).
- [ ] `prompts.py` + `llm.py`: panggilan Gemini JSON mode, retry/backoff, penanganan kuota (FR-09 s.d. FR-12).
- [ ] Uji dengan `extracted.md` dari Fase 2; simpan `result.json`.
- [ ] Tangani materi sangat panjang: potong per kelompok slide lalu gabungkan hasilnya, bila perlu.
- [ ] Tes unit validasi skema (JSON valid & tidak valid).

**Selesai bila:** dari PPT nyata dihasilkan `result.json` valid, isinya relevan dan tidak mengarang.

### Fase 4 — Renderer HTML, PDF, Flashcard

- [ ] `templates/summary.html.j2` + `render_html.py`: mandiri, responsif, print-friendly.
- [ ] `render_pdf.py`: HTML → PDF via Playwright (atau Edge headless); uji teks Indonesia & karakter khusus tidak rusak.
- [ ] `templates/flashcards.html.j2` + `render_flashcards.py`: flip-card, navigasi, acak, "sudah hafal" (localStorage), progres.
- [ ] Uji tampilan: buka HTML di laptop, buka PDF di HP, uji flashcard di browser HP.

**Selesai bila:** ketiga file terbuka bagus di laptop dan HP tanpa koneksi internet.

### Fase 5 — Integrasi end-to-end + pengiriman

- [ ] `pipeline.py`: orkestrasi unduh → ekstrak → LLM → render → simpan → kirim.
- [ ] Tombol inline **[HTML] [PDF] [Keduanya]** dan caption sebagai mata kuliah.
- [ ] Pesan status yang di-edit per tahap.
- [ ] `delivery.py`: kirim dokumen, kirim quiz poll (maks. `MAX_QUIZ_POLLS`, jeda ±1 detik, potong teks sesuai batas Telegram).
- [ ] `storage.py`: simpan sesuai FR-18/FR-19.
- [ ] Lock satu proses satu waktu (FR-05).

**Selesai bila:** kirim 1 PPT nyata → pemilik menerima ringkasan (sesuai pilihan), flashcard HTML, dan quiz poll; folder `data/` terisi lengkap.

### Fase 6 — Ketahanan & kenyamanan

- [ ] Penanganan semua error umum (file rusak, PPT kosong, kuota habis, timeout, jaringan putus) dengan pesan Indonesia.
- [ ] `run_bot.bat`: jalankan bot dalam loop agar restart otomatis bila crash.
- [ ] Tulis panduan di README: cara menjalankan, cara menjaga laptop tetap menyala (setting Sleep/Power di Windows), cara update dependensi, peringatan privasi (data dikirim ke Gemini free tier).
- [ ] (Opsional) `/riwayat`: 10 materi terakhir dari folder `data/`.
- [ ] Rapikan tes dan jalankan seluruh `pytest`.

**Selesai bila:** bot tahan dipakai harian, semua tes lulus, README lengkap.

### Fase 7 — Podcast (Fase 2 produk)

- [ ] `prompts.py`: prompt skrip dialog (FR-22), JSON `[{speaker, text}]`; validasi pydantic.
- [ ] `tts.py`: antarmuka `synthesize(text, voice)`; implementasi `edge-tts` dengan suara Ardi (A) dan Gadis (B); siapkan fallback (gTTS atau Piper) yang bisa dipilih lewat config.
- [ ] `podcast.py`: generate skrip → sintesis per baris → gabung mp3 dengan jeda → simpan `podcast.mp3` dan `podcast_script.md`.
- [ ] Tombol **[Buat Podcast]** setelah paket belajar terkirim; kirim lewat `send_audio`; tangani batas ukuran (FR-24).
- [ ] Uji: dengarkan hasilnya; periksa suara bergantian, tidak ada baris terpotong, durasi mendekati target.

**Selesai bila:** podcast mp3 terkirim dan enak didengar dari satu PPT nyata.

### Fase 8 — Opsional / Ide Lanjutan (jangan dikerjakan tanpa persetujuan)

- Membaca gambar/diagram slide dengan Gemini vision.
- Menggabungkan beberapa PPT jadi satu ringkasan.
- Mode multi-user: allowlist + batas harian per orang.
- Pindah hosting ke cloud gratis bila laptop tidak selalu menyala.

---

## 12. Kriteria Penerimaan Akhir

- [ ] Pemilik kirim PPT → dalam ±2 menit menerima ringkasan (format pilihan), flashcard HTML, dan quiz poll.
- [ ] Hasil sesuai isi materi, Bahasa Indonesia, tanpa karangan yang mencolok.
- [ ] Orang lain tidak bisa memakai bot.
- [ ] Tidak ada biaya sama sekali.
- [ ] Semua hasil tersimpan rapi per mata kuliah di `data/`.
- [ ] Podcast (Fase 7) terkirim dalam bentuk mp3 dengan dua suara.
- [ ] Bot tidak crash saat menerima file salah/rusak/terlalu besar.

## 13. Risiko & Mitigasi

| Risiko | Dampak | Mitigasi |
|---|---|---|
| Kuota gratis Gemini habis | Gagal memproses | Retry/backoff, pesan jelas, model Flash-class, 1 panggilan utama per materi |
| Nama model/API Gemini berubah | Panggilan error | Nama model dari `.env`, verifikasi dokumentasi di awal |
| `edge-tts` tidak resmi, bisa rusak | Podcast gagal | Antarmuka TTS yang bisa diganti + fallback |
| Laptop mati/sleep | Bot offline | Atur Power settings, `run_bot.bat`, README peringatan |
| PPT penuh gambar | Ringkasan kurang lengkap | Tandai slide minim teks, opsi vision di Fase 8 |
| Halusinasi AI | Ringkasan keliru | Prompt ketat, tanda "(tambahan)", catatan di README agar tetap cek ke materi asli |
| PPT > batas unduh Telegram | Tidak bisa diproses | Tolak dengan pesan jelas; saran kompres/pisah file |
| Token/API key bocor | Bot disalahgunakan | `.env` di `.gitignore`, jangan di-commit, regenerasi token bila bocor |

## 14. Keputusan yang Sudah Final

- Telegram sebagai kanal; long polling di laptop pemilik.
- Hanya untuk pemilik (saat ini); dikunci ke ID Telegram.
- Ringkasan: pemilik memilih HTML / PDF / keduanya lewat tombol setiap upload.
- Flashcard: HTML flip-card **dan** quiz poll Telegram.
- Podcast: Fase 2, dua suara (edge-tts), hanya perlu ada suara (kualitas setara NotebookLM bukan prioritas).
- Hasil juga disimpan di folder lokal per mata kuliah.
- Satu PPT = satu hasil.
- Semua gratis; Gemini lewat API key gratis AI Studio.
