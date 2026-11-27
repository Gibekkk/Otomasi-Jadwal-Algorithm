# Otomasi Jadwal — Algorithm Service (`startGenerate`)

Microservice Python yang menjalankan **algoritma penjadwalan kuliah** untuk sistem Otomasi Jadwal. Service ini **local-only** (hanya bisa diakses dari host tempat ia berjalan), dipicu oleh backend Java (**Otomasi-Jadwal-Backend**) setiap kali admin menekan tombol "Generate Jadwal", dan mengembalikan notifikasi selesai lewat callback HTTP ke backend tersebut.

---

## Daftar Isi

- [Peran dalam Sistem](#peran-dalam-sistem)
- [Tech Stack](#tech-stack)
- [Struktur Proyek](#struktur-proyek)
- [Arsitektur Algoritma](#arsitektur-algoritma)
- [Kontrak API](#kontrak-api)
- [Integrasi dengan Backend Java](#integrasi-dengan-backend-java)
- [Keterbatasan & Catatan Implementasi Saat Ini](#keterbatasan--catatan-implementasi-saat-ini)
- [Prasyarat](#prasyarat)
- [Konfigurasi Environment](#konfigurasi-environment)
- [Cara Menjalankan](#cara-menjalankan)
- [Deployment / CI-CD](#deployment--cicd)
- [Roadmap](#roadmap)

---

## Peran dalam Sistem

Backend Java (**Otomasi-Jadwal-Backend**) tidak menghitung jadwal kuliah sendiri. Saat admin memicu proses generate, backend Java memanggil service ini secara asynchronous, dan komputasi penjadwalan yang sesungguhnya (pencocokan dosen, ruangan/lab, dan slot waktu) dijalankan sepenuhnya di sini — dipisah dari proses backend utama agar tidak membebani proses tersebut.

Service ini membaca dan menulis langsung ke **database MariaDB yang sama** dengan backend Java, lewat model SQLAlchemy yang dipetakan ke tabel yang identik dengan entity JPA di backend (`categories`, `courses`, `lecturers`, `rooms`, `schedules`, `specializations`, dst).

---

## Tech Stack

| Komponen | Teknologi |
|---|---|
| Bahasa & Runtime | Python 3.12 |
| Web framework | Flask 3.x |
| ORM | SQLAlchemy 2.x (query data akademik untuk algoritma) |
| Akses DB langsung | PyMySQL (validasi & rotasi `secret_key`, di luar SQLAlchemy) |
| HTTP client | `requests` (callback ke backend Java) |
| Konfigurasi | `python-dotenv` |
| WSGI server (produksi) | Gunicorn — lihat [catatan](#keterbatasan--catatan-implementasi-saat-ini) |
| Container | Docker + Docker Compose |
| CI/CD | Jenkins (`Jenkinsfile`) |

---

## Struktur Proyek

```
Otomasi-Jadwal-Algorithm/
├── app.py                        # Entry point Flask, endpoint POST /startGenerate
├── test_end_to_end.py            # Test pipeline penuh (SQLite in-memory)
├── test_availability.py          # Test jam ketersediaan dosen part-time
├── test_scoring.py               # Test skor grouping & prioritas riwayat
├── test_fallback.py              # Test fallback bentrok ruangan, dosen pendamping, blok lab
├── requirements.txt
├── Dockerfile
├── docker-compose.yml
├── Jenkinsfile
├── .env.example
└── algorithm/
    ├── database.py                # Engine & session SQLAlchemy (koneksi terpisah dari app.py)
    ├── main.py                    # generate_timeline() — orkestrator utama algoritma
    ├── filter.py                  # Module 1 — ambil & filter data akademik aktif + riwayat mengajar dari DB
    ├── grouping.py                # Module 2 — kandidat dosen & ruangan/lab beserta skornya (bounded)
    ├── splitter.py                # Helper — pecah kapasitas course ke beberapa ruangan/lab
    ├── schedule_controller.py     # Module 5 — orkestrasi prioritas & pairing lab/non-lab
    ├── lecturer_scheduler.py      # Module 3 — penjadwalan course prioritas (dosen dulu, baru ruangan)
    ├── room_scheduler.py          # Module 4 — penjadwalan course non-prioritas (ruangan dulu, baru dosen)
    ├── room_fallback.py           # Module 7 — fallback bentrok ruangan untuk sisa course yang gagal
    ├── scheduling_common.py       # State bersama module 3, 4 & 7 (cegah double-booking), panjang blok
    ├── scheduling_pairing.py      # Loop pemrosesan + pairing teori/lab yang dipakai module 3, 4 & 7
    ├── persistence.py             # Module 6 — simpan hasil ke course_schedules / lectures / lecture_lecturers
    ├── lecturer_schedule.py       # Berkas lama, tidak di-import lagi (digantikan lecturer_scheduler.py)
    └── models/                    # Model SQLAlchemy: category, course, lecturer, room, schedule, specialization
```

---

## Arsitektur Algoritma

Proses generate jadwal (`algorithm.main.generate_timeline`) berjalan dalam beberapa tahap berurutan:

1. **Module 1 — Filter (`filter.py`)**: mengambil data mata kuliah, dosen, ruangan, lab, dan spesialisasi yang aktif dari database, sesuai semester ganjil/genap (`isOdd`) yang diminta. `get_lecturer_course_history()` juga membaca **riwayat mengajar** (`lecture_lecturers` → `lectures` → `course_schedules`) dari timeline_generation **lain** — generation yang sedang di-generate tidak dihitung.
2. **Module 2 — Grouping (`grouping.py`)**: untuk tiap mata kuliah, menghitung skor kecocokan (*priority rate*) terhadap kandidat dosen dan kandidat ruangan/lab (lihat [Skema Skor](#skema-skor)), mengurutkan kandidat dosen dari skor tertinggi, lalu memecah course berkapasitas besar ke beberapa ruangan/lab lewat `splitter.py` bila perlu.
3. **Module 5 — Orkestrasi (`schedule_controller.py`)**:
   - Memisahkan course yang tidak punya ruangan/lab sama sekali (di-skip), course *prioritas* (kandidat dosen **berskor tertinggi**-nya part-time, yaitu punya hari komitmen tetap), dan sisanya (*non-prioritas*).
   - Mengurutkan tiap kelompok dari jumlah kandidat dosen paling sedikit ("most-constrained-first").
   - Memasangkan entri ruangan biasa & lab dari course+index yang sama (harus diampu dosen utama yang sama).
4. **Module 3 — Lecturer Scheduler (`lecturer_scheduler.py`)**: menghabiskan course prioritas dengan strategi *dosen dulu, baru cari slot & ruangan*.
5. **Module 4 — Room Scheduler (`room_scheduler.py`)**: memproses course non-prioritas dengan strategi *ruangan/lab dulu, baru cari dosen yang kosong di slot tersebut*. Di sini skor dosen hanya menentukan urutan di antara dosen yang sama-sama kosong pada slot paling awal yang tersedia.
6. **Module 7 — Fallback Bentrok Ruangan (`room_fallback.py`)**: sisa unit yang tetap gagal dijadwalkan ulang dengan ruangan yang **boleh bentrok** — lihat [Fallback Bentrok Ruangan](#fallback-bentrok-ruangan).
7. Module 3, 4 & 7 berbagi objek `SchedulingState` (`scheduling_common.py`) yang sama, sehingga **dosen utama** tidak pernah dibooking dobel pada slot (hari + jam) yang sama, dan ruangan hanya bisa dobel lewat module 7. Satu sesi menempati **blok periode berurutan** (lihat [Panjang Blok Sesi](#panjang-blok-sesi)) — seluruh periode dalam blok itu yang dibooking, bukan hanya periode pertamanya.
8. **Module 6 — Persistence (`persistence.py`)**: menyimpan hasil penjadwalan ke `course_schedules`, `lectures`, dan `lecture_lecturers`. Hasil generate sebelumnya untuk `timeline_generation_id` yang sama dihapus lebih dulu (urut FK: `lecture_lecturers` → `lectures` → `course_schedules`), supaya generate ulang tidak menumpuk jadwal ganda. Course dengan `lecturer_count > 1` ditambahi dosen pendamping (lihat [Dosen Pendamping](#dosen-pendamping)).

### Skema Skor

Semua skor dibangun dari **level kecil `1..SCORE_LEVELS`** (default `10`). Kriteria yang harus selalu menang ditumpuk sebagai **tier** di atas rentang itu (`tier × SCORE_LEVELS + level`), bukan dengan pengali besar — jadi batas atas tiap skor pasti dan dihitung dari konstanta di `grouping.py`. Untuk resolusi lebih halus cukup naikkan `SCORE_LEVELS` (mis. `20`); semua batas ikut menyesuaikan.

**Skor dosen** (urut prioritas tertinggi → terendah):

| Tier | Dosen | Rentang skor (`SCORE_LEVELS = 10`) |
|---|---|---|
| 3 | Part-time + dosen riwayat | 31–40 |
| 2 | Part-time | 21–30 |
| 1 | Full-time + dosen riwayat | 11–20 |
| 0 | Full-time | 1–10 |
| — | Interdisipliner beda kategori (urutan tier di atas tetap berlaku, digeser ke bawah semua) | −40 … −1 |
| — | Tidak ada irisan spesialisasi (bukan kandidat) | 0 |

- **Part-time** = dosen yang punya baris `lecturer_schedules` (komitmen hari/jam tetap); **full-time** = tidak punya sama sekali. Part-time selalu didahulukan karena jadwalnya jauh lebih padat & tidak fleksibel.
- **Level kecocokan** di dalam tier = `ceil(irisan spesialisasi / spesialisasi course × SCORE_LEVELS)` — dibulatkan ke atas supaya irisan sekecil apa pun tetap ≥ 1.
- **Dosen riwayat** = pernah mengajar course ini di timeline_generation lain (sebagai dosen utama maupun pendamping, semester ganjil/genap mana pun). Dosen yang belum pernah tetap boleh masuk tier riwayat kalau **(a)** irisan spesialisasinya ≥ `HISTORY_OVERRIDE_MIN_FIT_SCORE` (default `2`) **dan (b)** sangat dibutuhkan di course ini: untuk part-time, sisa slot ketersediaannya setelah dikurangi kebutuhan course ada di `0..HISTORY_OVERRIDE_MAX_SLACK` (default `0`); full-time otomatis lolos syarat (b).
- Fitur riwayat bisa dimatikan lewat `PRIORITIZE_LECTURER_HISTORY = False`.

**Skor ruangan**: `SCORE_LEVELS − floor(kursi terbuang / kapasitas ruangan × SCORE_LEVELS)` → `1..10`, tie-break kapasitas terkecil — urutannya identik dengan rumus lama `course.capacity − room.capacity`.

**Skor lab**: `max(1, SCORE_LEVELS − jumlah spesialisasi lab yang tidak dibutuhkan course)` → `1..10` (0 kalau tidak beririsan) — urutannya identik dengan rumus lama selama selisihnya < `SCORE_LEVELS − 1`.

### Panjang Blok Sesi

| Sesi | Periode yang dibooking | `course_schedules.sks_count` yang disimpan |
|---|---|---|
| Course non-lab | `sksCount` | `sksCount` |
| Porsi teori course lab (`sksCount > 1`) | `sksCount − 1` | `sksCount − 1` |
| Porsi lab | `1 + LAB_EXTRA_PERIODS` (= 3) | `1` |

Backend Java menghitung sesi lab berlangsung `sks_count + 2` slot (`ScheduleService.LAB_EXTRA_SLOTS`) — untuk jam selesai, tampilan, export, dan cek bentrok. Generator membooking jumlah periode yang sama supaya sesi lain tidak ditaruh di 2 slot tambahan lab. **`LAB_EXTRA_PERIODS` di `scheduling_common.py` harus selalu sama dengan `LAB_EXTRA_SLOTS` di backend.**

### Fallback Bentrok Ruangan

Unit yang tetap gagal setelah module 3 & 4 diproses `room_fallback.py` dengan aturan yang sengaja meminimalkan gangguan ke data:

1. Jalan **paling akhir**, hanya untuk unit yang masih gagal. Sesi yang sudah terjadwal normal tidak dipindah atau diubah.
2. **Dosen utama tetap wajib bebas bentrok** dan sesuai jam ketersediaannya — yang boleh bentrok hanya ruangannya. Pasangan teori/lab tetap dipaksa dosen utama yang sama.
3. Ruangan hanya dipilih dari kandidat yang cocok (kapasitas & spesialisasi lab).
4. Dipilih kombinasi dengan **bentrok paling sedikit** (jumlah sesi yang sudah menempati ruangan itu, per periode di seluruh blok — sesi fallback lain ikut dihitung, jadi fallback tersebar dan tidak menumpuk di satu ruangan). Seri → dosen berskor tertinggi, lalu hari/jam paling awal, lalu ruangan paling cocok.
5. Tiap sesi fallback ditandai di `lectures.fallback_reason` (ruangan, hari, jam, jumlah periode beririsan). Tidak ada perubahan skema; backend juga menandainya lewat `GET /timeline/conflicts` / `hasConflict`.
6. Unit yang bahkan tidak punya dosen utama yang bisa mengajar tetap **unscheduled** — fallback ini khusus masalah ruangan.

Bisa dimatikan lewat `ALLOW_ROOM_OVERLAP_FALLBACK = False`. Jumlahnya dilaporkan di ringkasan generate sebagai `room_overlap_fallback_count`.

> **Catatan untuk admin:** `assertNoConflicts` di backend menolak (409) edit yang membiarkan sebuah sesi tetap bentrok dengan sesi lain. Selama dua sesi masih berbagi ruangan di jam yang sama, edit di tempat pada salah satunya akan ditolak — pindahkan dulu sesi yang bertanda fallback.

### Dosen Pendamping

Dosen pendamping (`lecturer_count − 1` orang) diambil dari kandidat berskor tertinggi selain dosen utama, **tanpa** cek bentrok jadwal maupun jam ketersediaan: seorang dosen boleh jadi pendamping di sesi yang beririsan dengan sesi lain yang ia ajar (sebagai utama atau pendamping). Satu-satunya yang dilarang adalah menjadi **dosen utama di dua sesi yang beririsan**. Backend memakai aturan yang sama (`TimelineConflictService` hanya mengecek dosen utama).

---

## Kontrak API

Satu-satunya endpoint HTTP yang diekspos:

### `POST /startGenerate`

**Request:**
```json
{ "secretKey": "<nilai kolom secret_key di tabel free_tables>" }
```

**Alur pemrosesan:**
1. Validasi `secretKey` terhadap kolom `free_tables.secret_key`. Tidak cocok → `401`.
2. Ambil `timeline_generation_id` & `is_odd` terkait dari `free_tables` / `timeline_generations`.
3. Rotasi `secret_key` (UUID baru di-hash SHA-256) dan **commit langsung saat itu juga**, sebelum algoritma dijalankan — supaya `secretKey` lama langsung tidak berlaku sejak generate dimulai, bukan baru setelah generate (yang bisa berjalan lama) selesai.
4. Jalankan `algorithm.generate_timeline(timeline_generation_id, is_odd)`.
5. Kirim `secret_key` baru (raw text, header `Content-Type: text/plain`) ke backend Java: `POST {JAVA_BASE_URL}{API_PREFIX}/timeline/generateComplete`.
6. Response `200` berisi ringkasan (`freeTableId`, `timelineGenerationId`, status callback).

**Contoh:**
```bash
curl -X POST http://127.0.0.1:8082/startGenerate \
  -H "Content-Type: application/json" \
  -d '{"secretKey": "<secret dari kolom secret_key di free_tables>"}'
```

**Syarat data:**
- Kolom `secret_key` (VARCHAR) harus ada di tabel `free_tables`.
- `free_tables` yang dipakai harus sudah terhubung ke sebuah `timeline_generation_id` yang valid.

---

## Integrasi dengan Backend Java

| Arah | Endpoint | Keterangan |
|---|---|---|
| Java → service ini | `POST http://startgenerate-service:8082/startGenerate` | Dipicu backend Java secara asynchronous saat admin generate jadwal. |
| Service ini → Java | `POST {JAVA_BASE_URL}{API_PREFIX}/timeline/generateComplete` | Dipanggil setelah proses generate selesai, membawa `secret_key` baru sebagai body plain text. Endpoint ini yang men-set `is_generating = false` di backend Java. |
| Service ini → Java | `POST {JAVA_BASE_URL}{API_PREFIX}/timeline/stopGenerate` | Dipanggil saat terjadi error database di tengah proses. **Lihat catatan di bawah.** |

> **Catatan kontrak `stopGenerate`:** path dan payload endpoint ini masih berupa asumsi pada kode (`GENERATE_STOP_PATH`, dapat dikonfigurasi lewat env var) dan belum tentu benar-benar tersedia di `TimelineController` backend Java. Sebelum mengandalkan notifikasi kegagalan ini di production, pastikan endpoint tersebut memang diimplementasikan pada backend Java, atau sesuaikan path/payload di `notify_generate_stopped()` agar cocok dengan kontrak yang sebenarnya.

---

## Keterbatasan & Catatan Implementasi Saat Ini

1. **Kontrak `stopGenerate` ke backend Java masih asumsi.** Path & payload endpoint ini (`GENERATE_STOP_PATH`, dapat dikonfigurasi lewat env var) belum dikonfirmasi ada di `TimelineController` backend Java — lihat bagian [Integrasi](#integrasi-dengan-backend-java).
2. **Co-lecturer sengaja tidak dicek bentrok** — lihat [Dosen Pendamping](#dosen-pendamping). Hanya dosen **utama** yang dijamin bebas bentrok.
3. **`unscheduled` hanya ditangani untuk masalah ruangan.** Unit yang gagal karena ruangan dijadwalkan lewat [fallback bentrok ruangan](#fallback-bentrok-ruangan); unit yang gagal karena tidak ada dosen utama yang bisa mengajar masih hanya dilaporkan lewat log & `unscheduled_count`, belum dicoba ulang lewat re-splitting ruangan/lab atau re-grouping dosen (TODO pada `schedule_controller.py`).
4. **Variabel environment yang dideklarasikan namun belum dipakai kode:** `JAVA_ADMIN_USERNAME`, `JAVA_ADMIN_PASSWORD`, dan `GENERATE_SLEEP_SECONDS` ada di `.env.example` tetapi tidak direferensikan di kode (tidak ada proses login ke backend Java, dan simulasi `sleep()` sudah dihapus).
5. **Pembagian porsi lab vs teori memakai asumsi tetap:** lihat [Panjang Blok Sesi](#panjang-blok-sesi). Sesuaikan `scheduling_common.session_duration` (dan `LAB_EXTRA_SLOTS` di backend) kalau aturan di kampus Anda berbeda.
6. **Module 4 (ruangan dulu) mengutamakan slot paling awal.** Untuk course non-prioritas, skor dosen hanya menentukan urutan di antara dosen yang sama-sama kosong di slot pertama yang tersedia — dosen riwayat yang sibuk di slot itu bisa kalah dari dosen lain yang kosong. Disengaja: dosen lain itu tetap bisa jadi dosen pendamping.
7. **Sesi fallback ikut dihitung sebagai riwayat mengajar** di generate berikutnya, karena penugasan dosen utamanya tetap valid (hanya ruangannya yang bentrok).

### Sudah diperbaiki pada versi ini

- **Hasil generate kini disimpan ke database** lewat `persistence.py` (module 6) — sebelumnya hanya struktur data di memori, sehingga backend Java menerima "generate selesai" padahal tidak ada jadwal yang tersimpan.
- **Error algoritma tidak lagi ditelan.** `generate_timeline()` sekarang rollback lalu melempar ulang exception, sehingga `app.py` benar-benar mendeteksi kegagalan dan memanggil `stopGenerate`, bukan `generateComplete`.
- **SQL rusak di `app.py` diperbaiki** — query `free_tables` sempat tertulis `from .free_tables` (bukan `FROM free_tables`), yang membuat setiap request gagal.
- **`Dockerfile` diperbaiki** — baris pertama sempat tertulis `from .python:3.12-slim` (bukan `FROM python:3.12-slim`), yang membuat build gagal.
- **`gunicorn` ditambahkan ke `requirements.txt`** (dibutuhkan oleh `CMD` di Dockerfile).
- **Booking kini per-blok, bukan per-periode.** Sebelumnya course 3 SKS hanya membooking 1 periode, sehingga course lain bisa dijadwalkan menimpa jam-jam yang sebenarnya masih terpakai.
- **Ketersediaan dosen dibaca sampai level jam** lewat tabel `lecturer_schedules_time` yang sebelumnya tidak pernah dibaca kode (ketersediaan hanya dianggap per-hari).
- **Query N+1 dihilangkan** — `courseSpecializations`, `lecturerSpecializations`, dan `lecturerSchedules` kini di-eager-load; pencocokan spesialisasi memakai `set` id yang dihitung sekali, bukan membangun ulang list di setiap pasangan course × dosen.
- **Loop pemrosesan yang terduplikasi di module 3 & 4 disatukan** ke `scheduling_pairing.py`. (`algorithm/lecturer_schedule.py` masih ada di repo sebagai berkas lama, tapi tidak di-import lagi.)
- **Prioritas riwayat mengajar dikembalikan** (sebelumnya ada di versi lama algoritma, commit `9bc7fa4`, lalu terhapus saat algoritma ditulis ulang), sekarang sebagai tier di skor dosen — lihat [Skema Skor](#skema-skor).
- **Skor kini terbatas (bounded).** Sebelumnya skor dosen 0–101, skor ruangan bisa sampai minus kapasitas ruangan terbesar, dan skor lab bertambah mengikuti jumlah spesialisasi; sekarang semuanya level kecil dengan batas atas pasti.
- **Dosen part-time diprioritaskan di atas full-time**, dan kandidat dosen diurutkan dari skor tertinggi sebelum penentuan course prioritas — sebelumnya `_split_priority` memakai kandidat pertama menurut urutan baris DB.
- **Urutan dosen interdisipliner tidak lagi terbalik.** Sebelumnya skornya dikali −1, sehingga di antara sesama dosen interdisipliner yang paling cocok justru dicoba paling akhir.
- **Blok lab dibooking 3 periode**, sama dengan perhitungan backend. Sebelumnya generator hanya membooking 1 periode, sehingga sesi lain bisa ditaruh di 2 slot sisanya dan backend menandainya bentrok (ruangan maupun dosen).
- **Fallback bentrok ruangan** (module 7) untuk unit yang gagal karena ruangan penuh.
- **`unscheduled_count` tidak lagi dobel** untuk entri pasangan teori/lab yang gagal.

---

## Prasyarat

- **Python 3.12**
- **MariaDB** — database yang sama dengan yang dipakai backend Java (Otomasi-Jadwal-Backend)
- **Backend Java (Otomasi-Jadwal-Backend)** berjalan dan dapat diakses, untuk menerima callback `generateComplete`
- **Docker & Docker Compose** — opsional, untuk menjalankan lewat container

---

## Konfigurasi Environment

Salin `.env.example` menjadi `.env`:

```env
DB_HOST=127.0.0.1
DB_PORT=3306
DB_NAME=jadwal
DB_USER=root
DB_PASS=

JAVA_BASE_URL=http://localhost:8080
API_PREFIX=/api/v1

JAVA_ADMIN_USERNAME=
JAVA_ADMIN_PASSWORD=

GENERATE_SLEEP_SECONDS=10

SERVER_HOST=127.0.0.1
SERVER_PORT=8082
```

| Variabel | Keterangan |
|---|---|
| `DB_HOST` / `DB_PORT` / `DB_NAME` / `DB_USER` / `DB_PASS` | Kredensial database MariaDB — **harus mengarah ke database yang sama** dengan backend Java. |
| `JAVA_BASE_URL` | Base URL backend Java, dipakai untuk callback `generateComplete` / `stopGenerate`. |
| `API_PREFIX` | Prefix API backend Java (default `/api/v1`). |
| `JAVA_ADMIN_USERNAME` / `JAVA_ADMIN_PASSWORD` | Dideklarasikan untuk kebutuhan login ke backend Java, **belum digunakan pada kode saat ini** (lihat [Keterbatasan](#keterbatasan--catatan-implementasi-saat-ini)). |
| `GENERATE_SLEEP_SECONDS` | Dideklarasikan untuk simulasi durasi generate, **belum dibaca oleh kode saat ini**. |
| `SERVER_HOST` / `SERVER_PORT` | Host & port Flask/Gunicorn. Default `127.0.0.1:8082` (local-only). |

---

## Cara Menjalankan

Service ini didesain **local-only** — tidak dimaksudkan untuk diakses langsung dari luar host tempatnya berjalan.

### Opsi A — Manual (tanpa Docker)

```bash
python -m venv venv
source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env          # sesuaikan isinya dengan DB & backend Java
python app.py
```

Server akan berjalan di `http://127.0.0.1:8082` (mode Flask development server).

### Opsi B — Docker Compose

```bash
cp .env.example .env          # sesuaikan isinya
docker compose up -d --build
```

`docker-compose.yml` mem-publish port sebagai **`127.0.0.1:8082:8082`** — hanya bisa diakses dari host itu sendiri (loopback), bukan dari jaringan luar. **Jangan** mengubahnya menjadi `8082:8082` saja, karena itu akan mem-bind ke semua interface dan membuka akses dari luar host.

Service juga tergabung ke Docker network eksternal `jadwal-network`, network yang sama dengan container backend Java, supaya dapat dipanggil lewat nama container (`startgenerate-service`).

### Menjalankan Test

Test memakai SQLite in-memory yang meniru skema MariaDB, jadi tidak butuh database maupun backend Java:

```bash
python test_end_to_end.py
python test_availability.py
python test_scoring.py
python test_fallback.py
```

Masing-masing mencetak `SEMUA TEST LOLOS.` dan exit code `0` kalau berhasil.

### Verifikasi Service Berjalan

```bash
curl -X POST http://127.0.0.1:8082/startGenerate \
  -H "Content-Type: application/json" \
  -d '{"secretKey": "test"}'
```

Response `401` (`"Secret key tidak valid"`) berarti service sudah aktif dan berhasil terhubung ke database (bukan error koneksi). Response `200` menandakan generate berhasil dipicu.

---

## Deployment / CI-CD

Pipeline (`Jenkinsfile`) menjalankan: **Checkout → Build Docker Image → Simpan image sebagai `.tar.gz` → Transfer via SCP/SSH ke server tujuan → Deploy dengan `docker compose up -d`**, diikuti health-check otomatis ke `/startGenerate` di server tujuan. Environment per-server disimpan sebagai Jenkins credential jenis *Secret file* (isi = isi `.env`), di-inject lewat parameter `ENV_CREDENTIAL_ID` (default `startgenerate-env`) — gunakan credential terpisah untuk tiap environment (mis. `startgenerate-env-staging`, `startgenerate-env-prod`).

Karena service ini *local-only*, agent Jenkins yang menjalankan tahap deploy diasumsikan **adalah** (atau memiliki akses SSH langsung ke) server tujuan.

---

## Roadmap

- [x] Fallback untuk course yang gagal karena ruangan penuh (module 7).
- [ ] Menangani `unscheduled` yang gagal karena tidak ada dosen utama, lewat re-splitting ruangan/lab atau re-grouping dosen.
- [ ] Mengonfirmasi/menyelaraskan kontrak endpoint `stopGenerate` dengan backend Java.
- [ ] Mempertimbangkan pengecekan bentrok untuk co-lecturer, kalau aturannya berubah.
