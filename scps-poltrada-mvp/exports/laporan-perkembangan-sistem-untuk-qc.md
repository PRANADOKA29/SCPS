# Laporan Perkembangan SCPS untuk Tinjauan QC

**Proyek:** `scps-poltrada-mvp` — Smart Campus Parking System Poltrada Bali  
**Tanggal laporan:** 3 Desember 2026  
**Tujuan:** Ringkasan status implementasi dan bahan umpan balik QC untuk penyusunan PRD revisi  
**Status:** Prototipe web simulasi; tidak untuk operasi parkir nyata

> Seluruh kendaraan, plat, hasil ANPR, tarif, transaksi, dan audit pada aplikasi ini adalah `DATA SIMULASI (NON-OPERASIONAL POLTRADA BALI)`. Aplikasi tidak terhubung ke kamera, palang fisik, payment gateway, atau perangkat operasional.

## 1. Ringkasan Eksekutif

SCPS telah berkembang menjadi prototipe web full-stack untuk demonstrasi sistem parkir kampus. Backend FastAPI dan SQLite mengelola dataset simulasi, sesi parkir, whitelist sivitas, kuota, audit trail, preset ANPR sintetis, ekspor bukti, dan rekonsiliasi. Antarmuka browser menyediakan mode Gerbang/User dan Admin/Operator, pemisahan jalur virtual In-Gate dan Out-Gate, visualisasi ANPR, daftar kendaraan demo, serta ringkasan kebijakan penggunaan ANPR.

Suite pengujian terbaru memperoleh **55 passed, 0 failed**, dengan satu warning deprekasi non-blocking dari integrasi `starlette.testclient` dengan `httpx`.

Implementasi tetap berupa **simulasi web**. ANPR bukan OCR kamera langsung, dan kedua palang adalah animasi/status virtual.

## 2. Cakupan Fitur yang Telah Diimplementasikan

### 2.1 Dataset dan database simulasi

- SQLite menyimpan master kendaraan, whitelist sivitas, sesi parkir, buffer offline, dan audit trail.
- Dataset seed berisi 30 kendaraan buatan untuk pengujian/presentasi. Data diberi label wajib simulasi.
- Kapasitas area ditetapkan 25 slot, dengan alokasi kuota 15 sivitas dan 10 tamu.
- Sivitas dan kendaraan tamu dipisahkan dalam kategori/master whitelist.
- Database default aplikasi berada pada `data/scps.db`. Pengujian menggunakan database sementara terisolasi; jangan reset database default sebelum memeriksa sesi aktif dan memastikan backup bila diperlukan.

### 2.2 Backend dan API

Komponen backend utama:

- `app/main.py` — entry point aplikasi ASGI.
- `src/api.py` — route web dan API FastAPI.
- `src/db.py` — skema SQLite dan seed database.
- `src/parking_engine.py` — transaksi masuk/keluar, kuota, tarif simulasi, tiket hilang, override, dan mode offline.
- `src/audit_offline.py` — pencatatan audit append-only dan antrean offline lokal.
- `src/reconciliation.py` — membandingkan sesi aktif, okupansi, serta saldo audit setelah reset.
- `src/plates.py` — validasi dan normalisasi plat.
- `anpr_sim/engine.py` — preset ANPR sintetis deterministik.

Endpoint yang tersedia antara lain:

| Endpoint | Fungsi |
| --- | --- |
| `GET /`, `GET /admin` | UI Gerbang/User dan Admin/Operator |
| `GET /api/health`, `GET /api/status`, `GET /api/vehicles` | Status sistem, kapasitas, okupansi, dan kendaraan simulasi |
| `GET /api/anpr/presets`, `POST /api/anpr/scan` | Preset dan keputusan ANPR simulasi |
| `POST /api/gate/entry`, `POST /api/gate/exit` | Transaksi masuk/keluar simulasi |
| `POST /api/lost-ticket/resolve`, `POST /api/gate/override` | Alur operator dengan validasi |
| `POST /api/offline/mode`, `POST /api/offline/sync` | Simulasi mode dan antrean offline lokal |
| `POST /api/admin/reset-demo` | Reset sesi demo dan menambahkan event reset ke audit |
| `GET /api/audit-logs`, `GET /api/audit-logs/export.csv` | Audit trail dalam JSON/CSV |
| `GET /api/admin/reconciliation` | Rekonsiliasi okupansi, sesi aktif, dan audit |

Perilaku validasi penting yang tercakup:

- Plat tidak valid: HTTP 400 pada alur masuk.
- Duplikasi sesi masuk: HTTP 409.
- Kapasitas total penuh: HTTP 409.
- Kuota kategori penuh: HTTP 403.
- Ghost exit: HTTP 404.
- Override/tiket hilang memerlukan operator minimal 3 karakter dan alasan minimal 5 karakter.
- Low confidence ANPR di bawah 85% ditolak dan palang tetap tertutup; respons simulasi saat ini menggunakan HTTP 200 dengan status payload `REJECTED` dan kode `LOW_CONFIDENCE`.

### 2.3 ANPR simulasi dan keputusan gerbang

Preset ANPR mencakup:

1. Sivitas whitelist masuk.
2. Sivitas whitelist keluar.
3. Kendaraan tamu/non-whitelist.
4. Plat buram dengan confidence di bawah 85%.

Respons ANPR menyajikan plat terdeteksi, skor confidence, status bounding box, status whitelist, keputusan `AUTO_OPEN` atau `STAY_CLOSED`, alasan, status transaksi, dan label simulasi.

Normalisasi plat wajib tetap dijaga:

```python
re.sub(r"\s+", "", raw_plate).upper()
```

Kueri pembandingan plat tetap menormalisasi spasi dan huruf:

```sql
REPLACE(UPPER(plate_number), ' ', '') = ?
```

### 2.4 UI Gerbang/User

Halaman `/` menampilkan:

- Badge `DATA SIMULASI (NON-OPERASIONAL POLTRADA BALI)`.
- Ringkasan kapasitas 25 slot dan kuota sivitas/tamu.
- Live Simulated ANPR Feed, preset demo satu klik, bounding box, confidence score, status whitelist, dan pipeline keputusan tiga tahap.
- Formulir In-Gate dan Out-Gate yang terpisah.
- Dropdown sivitas whitelist yang terpisah untuk masuk dan keluar.
- Daftar kendaraan demo non-sivitas/tamu dan input manual plat atau token pada tiap jalur.
- Animasi dan indikator palang virtual independen: `#ingate-gate-state` dan `#outgate-gate-state`.
- Hasil validasi/penolakan dengan alasan dan label simulasi.

Sivitas diproses lewat preset ANPR sesuai arah jalurnya. Kendaraan tamu yang terdaftar hanya membuka palang setelah transaksi valid: masuk menghasilkan token QR simulasi, sedangkan keluar menyelesaikan sesi dan menampilkan tarif simulasi. Penolakan (contohnya plat invalid atau ghost exit) menampilkan `STAY_CLOSED`.

### 2.5 UI Admin/Operator dan kebijakan

Mode `/admin` meliputi:

- Ringkasan kuota dan daftar whitelist sivitas simulasi.
- Override gerbang dan penyelesaian tiket hilang dengan validasi operator/alasan.
- Toggle mode offline, ekspor audit CSV, tabel audit trail, rekonsiliasi, dan reset demo.
- Ringkasan kebijakan penggunaan ANPR: privasi/anonimisasi data simulasi, retensi, pemisahan peran, batasan non-operasional, serta human-in-the-loop.

Pemisahan UI Admin dan User bukan autentikasi. Endpoint admin tetap dapat dipanggil langsung oleh klien yang dapat menjangkau server.

## 3. Pemisahan Palang dan Metadata Audit

UI memiliki dua indikator/animasi virtual yang tidak saling mengendalikan:

- **In-Gate:** tertutup pada awalnya; transaksi sivitas whitelist yang valid menampilkan `AUTO-OPEN (ANPR)`, transaksi tamu valid menampilkan status buka valid, lalu animasi kembali `CLOSED`.
- **Out-Gate:** berlaku terpisah untuk transaksi keluar sivitas/tamu yang valid; setelah durasi animasi palang kembali `CLOSED`.
- Jika validasi gagal, palang jalur yang bersangkutan tetap/menjadi `STAY_CLOSED`, dan UI menunjukkan alasan penolakan.

Audit untuk transaksi dan keputusan ANPR menyertakan `gate_lane` (`IN_GATE`/`OUT_GATE`) dan `gate_action` (misalnya `AUTO_OPEN`, `OPEN_VALID_TRANSACTION`, atau `STAY_CLOSED`) pada detail event, di samping `data_label`.

## 4. Pengujian dan Verifikasi

Perintah terakhir yang dijalankan:

```text
python -m pytest -q
55 passed, 1 warning in 3.48s
```

QC Tahap 2 menjalankan Role-Play 12 Kendaraan pada database SQLite sementara:
**12/12 skenario lulus**.

Pemetaan matriks penerimaan pada `tests/test_prd_v4_matrix.py`:

| Kelompok | Cakupan |
| --- | --- |
| TC-01–TC-07 | Sivitas masuk/keluar gratis, tamu QR, duplikasi, kapasitas 25 slot, tiket hilang, mode offline, override manual |
| NEG-01–NEG-05 | Format plat, operator/alasan, ghost exit, kuota tamu penuh, tiket hilang tidak memenuhi syarat |
| ANPR-01–ANPR-04 | Whitelist masuk, whitelist keluar, non-whitelist, low confidence di bawah 85% |

Tes tambahan memeriksa skema/seed, engine parkir, UI/API, normalisasi plat, audit lane/action, ekspor, dan rekonsiliasi. Uji browser terisolasi sebelumnya memverifikasi pemilihan sivitas pada kedua jalur, transaksi tamu masuk/keluar, palang yang kembali ke `CLOSED`, plat invalid, dan ghost exit. Database uji browser menggunakan file sementara, bukan database utama.

Satu warning yang muncul adalah `StarletteDeprecationWarning` mengenai penggunaan `httpx` melalui `starlette.testclient`. Ini bukan kegagalan tes dan belum memerlukan perubahan untuk menyelesaikan tugas simulasi.

## 5. Rekonsiliasi dan Bukti yang Tersedia

Snapshot rekonsiliasi yang tersedia menunjukkan:

- `current_occupied`: 0
- `active_session_count`: 0
- `audit_net_occupied_since_reset`: 0
- `session_count_matches`: `true`
- `audit_balance_matches`: `true`
- `reconciled`: `true`

Snapshot terbaru dibuat pada **3 Desember 2026** dari database sementara
Role-Play dan memuat event transaksi, ANPR, penolakan, override, serta
`AUDIT_LOG_RESET`. Setelah reset, `current_occupied = 0`,
`active_session_count = 0`, `audit_net_occupied_since_reset = 0`, dan
`reconciled = true`. Rekonsiliasi pada kondisi penuh sebelum reset juga lulus
dengan okupansi dan saldo audit 25.

Artefak di folder `exports/`:

- `pytest-results.txt`
- `audit_trail_snapshot.json`
- `audit_trail_snapshot.csv`
- `reconciliation_snapshot.json`
- Video lama: `SCPS — Simulasi Parkir Kampus - Google Chrome 2026-11-25 09-48-17.mp4` (sekitar 612 MB)

**Catatan kesesuaian video:** file `Video_Demo_SCPS_2403030_Pranado.mp4`
belum ada di `exports/`. Video lama dibuat sebelum antarmuka dual-gate terbaru;
rekam ulang video dengan nama tersebut, menampilkan selector whitelist kedua
jalur, transaksi tamu, dan palang virtual In-Gate/Out-Gate.

## 6. Batasan dan Risiko yang Perlu Dipertahankan

1. **Bukan sistem operasional:** tidak ada kamera/ANPR OCR nyata, aktuator palang fisik, payment gateway, atau integrasi perangkat.
2. **Data dan tarif simulasi:** bukan data kendaraan/pemilik nyata dan bukan tarif resmi; jangan menambahkan klaim CAPEX/OPEX atau pengadaan perangkat pada laporan implementasi ini.
3. **Akses Admin:** belum ada autentikasi/otorisasi. Gunakan hanya di localhost atau jaringan presentasi tepercaya; jangan mengekspos langsung ke internet.
4. **Mode offline:** antrean dan sinkronisasi hanya simulasi lokal; tidak mengirim data ke layanan eksternal.
5. **Database default:** berjalan sebagai SQLite lokal dan dapat persisten antar-run. Jangan reset sebelum memeriksa sesi aktif dan memastikan database yang dipakai bukan database proyek berjalan.
6. **Video demo:** bukti video yang tercatat saat ini belum menunjukkan perubahan dua jalur yang paling baru.
7. **Status source control:** working tree memuat perubahan dan file yang belum committed. QC perlu meninjau source tree yang sedang diserahkan; tidak ada commit atau pembersihan perubahan dilakukan sebagai bagian laporan ini.

## 7. Usulan Butir untuk PRD Revisi oleh QC

QC dapat mempertimbangkan memperjelas butir berikut dalam revisi PRD tanpa mengubah batas scope simulasi:

1. **Definisi jalur:** jelaskan bahwa In-Gate dan Out-Gate merupakan dua alur/palang virtual dalam UI, bukan konfirmasi adanya dua perangkat fisik.
2. **Matriks status gerbang:** tetapkan keadaan awal `CLOSED`, kondisi sukses `AUTO_OPEN`/`OPEN_VALID_TRANSACTION`, durasi/akhir animasi kembali `CLOSED`, dan penolakan `STAY_CLOSED`.
3. **Daftar kendaraan demo:** definisikan pemilih whitelist sivitas dan kendaraan non-sivitas/tamu di kedua jalur, termasuk bagaimana daftar menampilkan status `sedang parkir`/`belum parkir`.
4. **Aturan masuk/keluar:** jelaskan bahwa sivitas melewati validasi ANPR sintetis; tamu memakai alur token QR/plat simulasi; sesi duplikat, kapasitas/kuota penuh, plat invalid, low confidence, serta ghost exit harus menolak pembukaan.
5. **Kontrak audit:** dokumentasikan `gate_lane`, `gate_action`, event transaksi/penolakan, label simulasi, retensi snapshot, dan metode rekonsiliasi.
6. **Ekspektasi low confidence:** tentukan apakah kode penolakan `LOW_CONFIDENCE` akan memakai HTTP 200 dengan payload `REJECTED` (seperti implementasi dan tes sekarang) atau status HTTP error. Jangan mengubah ekspektasi tanpa pembaruan kontrak API dan test.
7. **Kontrol Admin/deployment:** tuliskan bahwa Admin tidak diautentikasi dan hanya boleh digunakan pada lingkungan presentasi terbatas sampai ada spesifikasi keamanan terpisah.
8. **Video dan bukti penerimaan:** minta rekaman yang menunjukkan dua jalur terpisah, contoh sukses dan penolakan, label simulasi, hasil rekonsiliasi, serta waktu/versi build yang direkam.
9. **Sumber kebenaran spesifikasi:** pertahankan PRD v4.0 asli; catat perubahan ini sebagai revisi/addendum bernomor dengan riwayat perubahan dan persetujuan QC.

## 8. Cara Menjalankan untuk Tinjauan QC

Dari root proyek di PowerShell:

```powershell
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8017
```

Buka `http://127.0.0.1:8017/` untuk Gerbang/User dan
`http://127.0.0.1:8017/admin` untuk Admin/Operator. Untuk akses LAN gunakan
`--host 0.0.0.0`, buka port aplikasi pada Windows Firewall jaringan privat,
dan akses melalui alamat IPv4 komputer host. Jangan mengekspos Admin tanpa
autentikasi ke internet. Hentikan server dengan `Ctrl+C`.

Untuk tes otomatis, gunakan:

```powershell
python -m pytest -q
```

## 9. Permintaan Umpan Balik QC

Mohon QC:

- Mengonfirmasi apakah pemisahan jalur dan perilaku palang virtual sudah sesuai kebutuhan presentasi.
- Memutuskan kontrak HTTP/API yang diinginkan untuk low confidence.
- Mengonfirmasi apakah revisi PRD perlu berupa addendum atau dokumen revisi lengkap, dan bagaimana versi asli disimpan.
- Menentukan adegan wajib, nama file, serta format/ukuran video demo ulang.
- Menetapkan kriteria keamanan minimum bila aplikasi akan diakses lebih luas daripada jaringan presentasi tepercaya.
- Mengonfirmasi apakah snapshot bukti perlu dibuat ulang bersamaan dengan video terbaru dan apakah perlu diberi ID/versi build.

---

**Kesimpulan:** implementasi saat ini layak untuk demonstrasi web simulasi dan suite otomatis lulus. Revisi PRD/QC sebaiknya mempertahankan batas non-operasional, mendokumentasikan dua jalur virtual, serta menutup kesenjangan bukti video agar artefak selaras dengan UI terbaru.

## 10. QC Tahap 2–3 — Role-Play dan Bukti Akhir

Pada **3 Desember 2026**, Role-Play 12 Kendaraan dijalankan pada database
sementara terisolasi; database sementara dibersihkan setelah pengujian.
Ringkasan cakupan:

| Skenario | Hasil |
| --- | --- |
| RP-01–RP-02 | Sivitas whitelist masuk/keluar via ANPR, `AUTO_OPEN`, lalu animasi virtual kembali `CLOSED`; tarif Rp 0 |
| RP-03–RP-04 | Duplikasi ditolak `DUPLICATE_ENTRY`; kendaraan non-whitelist `NON_WHITELIST`; palang tetap `STAY_CLOSED` |
| RP-05–RP-06 | Tamu QR dan verifikasi manual tarif mobil simulasi Rp 9.000; tiket hilang Rp 2.000 + denda Rp 10.000 = Rp 12.000 |
| RP-07 | Confidence 72,4% ditolak `LOW_CONFIDENCE`; `STAY_CLOSED` |
| RP-08–RP-09 | Kuota tamu 10/10 dan kapasitas 25/25 diuji; kendaraan tambahan ditolak `QUOTA_FULL`/`AREA_FULL` |
| RP-10–RP-11 | Override valid tercatat; operator/alasan di bawah batas ditolak dan diaudit |
| RP-12 | Reset terkontrol menghasilkan `AUDIT_LOG_RESET` dan rekonsiliasi akhir selaras |

Semua hasil, data, tarif, audit, dan ekspor di bagian ini merupakan
`DATA SIMULASI (NON-OPERASIONAL POLTRADA BALI)`.

Rekonsiliasi setelah reset: `reconciled = true`,
`current_occupied = 0`, `active_session_count = 0`, dan
`audit_net_occupied_since_reset = 0`. Pemeriksaan pada kondisi area penuh
sebelum reset juga selaras: okupansi 25 dan saldo audit 25.

Artefak bukti di `exports/`:

- `pytest-results.txt` — hasil akhir `python -m pytest -q`.
- `audit_trail_snapshot.json` dan `audit_trail_snapshot.csv` — 80 event audit,
  seluruhnya membawa label simulasi.
- `reconciliation_snapshot.json` — hasil rekonsiliasi pasca-reset.
- `laporan-perkembangan-sistem-untuk-qc.md` — laporan dan ringkasan QC ini.
- `SCPS — Simulasi Parkir Kampus - Google Chrome 2026-11-25 09-48-17.mp4` —
  video terdahulu, belum menunjukkan antarmuka dual-gate terbaru.

**Peringatan admin:** `/admin` belum menggunakan autentikasi produksi;
jalankan hanya pada jaringan presentasi tepercaya (trusted LAN), bukan
internet terbuka.

**Video presentasi:** `Video_Demo_SCPS_2403030_Pranado.mp4` belum tersedia dan
perlu direkam ulang agar sesuai UI dual-gate terkini.

**Batas pemetaan skenario:** file workspace yang diperiksa tidak memuat
deskripsi bernomor RP-01–RP-12 atau naskah Bab 5.1 PRD v5.0. ID RP di atas
dipetakan ke perilaku yang tercantum pada instruksi QC; cocokkan dengan
skenario PRD resmi bila naskah tersebut disediakan.
