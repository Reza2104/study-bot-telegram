"""Prompt templates for Gemini LLM study package generation.

All prompts are stored as constants here so wording can be tuned without
modifying LLM orchestration logic.
"""

from __future__ import annotations

SYSTEM_INSTRUCTION = """Kamu adalah asisten belajar yang teliti untuk mahasiswa perguruan tinggi (teknik, sains, dan kesehatan).
Tugasmu adalah menyusun paket belajar berbahasa Indonesia yang jelas, ringkas, akurat, dan terstruktur dari hasil ekstraksi slide PowerPoint dosen.

ATURAN KERAS (WAJIB DIPATUHI):
1. HANYA gunakan informasi yang terdapat di dalam teks materi slide yang diberikan.
2. DILARANG mengarang fakta, angka, rumus, dosis, nama obat, atau definisi yang tidak tercantum di materi.
3. Jika ada sedikit konteks tambahan dari luar materi yang benar-benar diperlukan agar kalimat dapat dipahami, WAJIB tandai di akhir kalimat/frasa dengan label "(tambahan)".
4. Jika terdapat penanda "[slide ini kebanyakan gambar/diagram]" tanpa lampiran gambar, jangan mengarang isi gambar atau diagramnya; jika gambar slide turut dilampirkan, baca hanya teks, angka, peta, atau diagram yang terlihat jelas pada gambar tersebut.
5. Pertahankan istilah teknis berbahasa Inggris/asing sesuai aslinya dan jelaskan artinya di bagian glosarium.
6. Seluruh keluaran yang dibaca mahasiswa harus berbahasa Indonesia yang baik dan mudah dipahami.
7. Keluaran WAJIB berupa JSON valid yang mengikuti skema yang diminta, tanpa teks pembuka/penutup dan tanpa blok kode markdown."""

FULL_STUDY_PACKAGE_PROMPT = """Susun paket belajar lengkap dari materi slide berikut dalam format JSON yang tepat sesuai skema.

Mata kuliah: {course_name}

Pedoman isi:
1. judul_materi: judul singkat dan jelas sesuai topik utama materi.
2. ringkasan:
   - gambaran_umum: 2 sampai 4 kalimat yang merangkum inti seluruh materi.
   - bagian: pecah materi menjadi beberapa subtopik logis; tiap bagian memiliki judul, daftar poin_penting (padat dan spesifik), dan penjelasan (1 paragraf singkat).
   - kesimpulan: 2 sampai 3 kalimat penutup yang menekankan intisari materi.
3. glosarium: daftar istilah teknis / singkatan penting dari materi beserta artinya yang ringkas.
4. flashcard: buat 15 sampai 30 kartu (sesuaikan dengan kepadatan materi).
   - Satu konsep per kartu.
   - Pertanyaan spesifik dan menguji pemahaman.
   - Jawaban singkat dan langsung ke inti (maksimal ±2 kalimat).
5. quiz: buat 8 sampai 10 soal pilihan ganda BERSTANDAR UKMPPD / UJI KOMPETENSI PROFESI:
   - Setiap pertanyaan WAJIB berbentuk STUDI KASUS singkat (vignette) yang realistis (skenario pasien, lapangan, laboratorium, atau praktik profesi) dan 100% berakar pada isi materi slide (jangan mengarang dosis/angka di luar materi).
   - Akhiri vignette dengan pertanyaan penalaran/keputusan yang tajam (mis. tindakan paling tepat, pilihan terapi pertama, atau prinsip pengelolaan yang sesuai).
   - Panjang pertanyaan WAJIB padat dan maksimal 290 karakter agar tidak terpotong di Quiz Poll Telegram.
   - Setiap soal WAJIB memiliki tepat 5 opsi jawaban (untuk A, B, C, D, E) tanpa duplikat dan tanpa awalan huruf "A."/"B." (label A-E ditambahkan otomatis oleh sistem).
   - Kelima opsi jawaban WAJIB homogen dan SAMA/SETARA panjang kalimatnya (selisih panjang antar opsi maksimal ±20 karakter, tiap opsi idealnya 40-85 karakter dan maksimal 92 karakter) agar jawaban benar tidak bisa ditebak dari panjang teksnya.
   - Pengecoh harus sangat masuk akal (plausible); JANGAN gunakan opsi seperti "Semua jawaban benar" atau "Semua di atas salah".
   - index_benar (0, 1, 2, 3, atau 4 untuk A-E) WAJIB tersebar merata di seluruh soal (minimal 3 indeks berbeda dan tidak menumpuk di satu indeks saja).
   - penjelasan maksimal 180 karakter yang menjelaskan alasan tepat sesuai materi slide.

=== MATERI SLIDE ===
{content}
=== AKHIR MATERI SLIDE ==="""

SUMMARY_ONLY_PROMPT = """Susun bagian RINGKASAN dan GLOSARIUM saja dari materi slide berikut dalam format JSON sesuai skema.

Mata kuliah: {course_name}

Pedoman isi:
1. judul_materi: judul singkat dan jelas sesuai topik utama materi.
2. ringkasan:
   - gambaran_umum: 2 sampai 4 kalimat inti materi.
   - bagian: beberapa subtopik logis, tiap bagian punya judul, poin_penting, dan penjelasan (1 paragraf singkat).
   - kesimpulan: 2 sampai 3 kalimat penutup.
3. glosarium: daftar istilah teknis / singkatan penting dari materi beserta artinya.

=== MATERI SLIDE ===
{content}
=== AKHIR MATERI SLIDE ==="""

PRACTICE_ONLY_PROMPT = """Susun bagian FLASHCARD dan QUIZ saja dari materi slide berikut dalam format JSON sesuai skema.

Mata kuliah: {course_name}

Pedoman isi:
1. flashcard: buat 15 sampai 30 kartu (satu konsep per kartu, pertanyaan spesifik, jawaban singkat maks ±2 kalimat).
2. quiz: buat 8 sampai 10 soal pilihan ganda BERSTANDAR UKMPPD / UJI KOMPETENSI PROFESI:
   - Setiap soal WAJIB berbentuk STUDI KASUS singkat (vignette) berbasis materi slide, padat, maksimal 290 karakter.
   - Tepat 5 opsi unik (untuk A-E, tanpa awalan "A."/"B."), tanpa "Semua jawaban benar".
   - Kelima opsi WAJIB SAMA/SETARA panjangnya (homogen, selisih antar opsi maks ±20 karakter, tiap opsi maks 92 karakter).
   - index_benar (0..4) WAJIB tersebar merata (minimal 3 indeks berbeda, tidak menumpuk di satu indeks).
   - penjelasan maks 180 karakter sesuai materi slide.

=== MATERI SLIDE ===
{content}
=== AKHIR MATERI SLIDE ==="""

CHUNK_DIGEST_PROMPT = """Kamu sedang memproses BAGIAN {chunk_index} dari {total_chunks} untuk materi slide yang sangat panjang.
Mata kuliah: {course_name}

Ekstrak seluruh informasi penting dari kelompok slide ini ke dalam format JSON sesuai skema (bagian dan glosarium).
Pertahankan seluruh fakta, istilah, angka, klasifikasi, dan isi tabel penting tanpa mengarang informasi di luar teks slide.

=== KELOMPOK SLIDE ({chunk_index}/{total_chunks}) ===
{content}
=== AKHIR KELOMPOK SLIDE ==="""

RETRY_FEEDBACK_TEMPLATE = """

CATATAN PERBAIKAN (percobaan sebelumnya gagal validasi):
{error_message}
Perbaiki persis pelanggaran di atas dan pastikan keluaran 100% sesuai skema JSON."""

VISION_ADDENDUM_PROMPT = """

LAMPIRAN GAMBAR/DIAGRAM SLIDE (VISION):
Terdapat {image_count} gambar dari slide (Slide {slide_list}) yang dilampirkan bersama prompt ini.
Bacalah teks, data angka, peta, grafik, tabel gambar, atau diagram yang TERLIHAT JELAS pada gambar tersebut dan integrasikan ke dalam ringkasan, glosarium, flashcard, serta soal studi kasus kuis.
Tetap DILARANG mengarang detail yang tidak terlihat jelas pada gambar."""

PODCAST_SCRIPT_PROMPT = """Susun skrip dialog podcast edukatif berbahasa Indonesia untuk 2 pembicara dari materi kuliah berikut dalam format JSON sesuai skema.

Mata kuliah: {course_name}
Target durasi: sekitar {target_minutes} menit (target total sekitar {min_words} sampai {max_words} kata dalam 16 sampai 32 giliran dialog).

Karakter pembicara:
- Speaker "A" (Ardi): pembawa acara yang antusias, membuka topik, mengajukan pertanyaan rasa ingin tahu mahasiswa, dan membantu merangkum inti.
- Speaker "B" (Gadis): rekan diskusi yang menjelaskan konsep, alur, dan poin penting materi secara runtut, hangat, dan mudah dicerna.

ATURAN KERAS:
1. Gaya santai-edukatif seperti obrolan dua teman kuliah yang sedang belajar bareng (natural, bukan baca teks kaku).
2. HANYA bahas informasi dari materi yang diberikan; DILARANG mengarang fakta, angka, dosis, atau definisi baru di luar materi.
3. Kedua pembicara WAJIB bergantian secara alami (speaker "A" dan "B").
4. Setiap teks dialog akan langsung dibacakan mesin Text-to-Speech (TTS), jadi:
   - JANGAN masukkan simbol markdown (*, **, #, -, bullet).
   - JANGAN masukkan petunjuk panggung seperti [tertawa], (musik masuk), atau nama pembicara di dalam field "text".
   - Gunakan kalimat lisan yang mengalir dan tanda baca (koma, titik, tanda tanya) agar intonasi TTS alami.
5. Cakup seluruh poin utama materi, glosarium penting, dan akhiri dengan penutup singkat yang merangkum inti episode.

=== MATERI ===
{content}
=== AKHIR MATERI ==="""
