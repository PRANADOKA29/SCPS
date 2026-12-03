# Smart Campus Parking System (SCPS) Poltrada Bali

**Prototype-Only Academic MVP** — Tahap 4: API lokal, dashboard simulasi,
logika inti parkir, human-in-the-loop, audit append-only, dan buffer offline.

Seluruh entri kendaraan dalam `data/vehicles_sim_30.json` adalah data
buatan untuk pengujian dan diberi label
`DATA SIMULASI (NON-OPERASIONAL POLTRADA BALI)`. Data ini bukan data
kendaraan atau pemegang kendaraan yang sebenarnya. Proyek ini tidak mencakup
biometrik wajah maupun payment gateway asli. Tarif pada konfigurasi hanya
simulasi akademik dan bukan tarif resmi Poltrada Bali.

## Struktur

```text
config/   Konfigurasi aplikasi
data/     Dataset simulasi kendaraan dan lokasi database lokal
src/      Paket aplikasi, termasuk pengelola database SQLite
tests/    Pengujian
```

## Persiapan dan pengujian

Gunakan Python 3.10 atau lebih baru. Dari direktori proyek:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pytest
```

Database dapat diinisialisasi dan diisi dengan dataset menggunakan
`DatabaseManager.init_db(...)` dan `DatabaseManager.seed_vehicles_from_json(...)`
dari `src.db`, atau jalankan `python database/init_db.py`. Gunakan
`ParkingEngine(db_path)` dari `src.parking_engine`
untuk alur parkir dan operasi human-in-the-loop. Alokasi kuota adalah 15
Sivitas dan 10 Tamu,
dengan kapasitas keseluruhan 25 kendaraan. Tamu dikenai tarif simulasi per jam
atau fraksi jam; Sivitas tidak dikenai tarif. Penyelesaian tiket hilang
menerapkan denda simulasi, sedangkan override gerbang hanya mencatat aksi,
operator, dan alasan (tidak mengontrol gerbang fisik).

Audit tersimpan append-only di SQLite. Aktifkan buffer dengan
`engine.set_offline_mode(True)`; mengubahnya kembali ke `False` akan menandai
event lokal tertunda sebagai tersinkronisasi dalam simulasi. Sinkronisasi ini
tidak mengirim data ke layanan/server eksternal. Tidak ada integrasi payment
gateway.

## Menjalankan API dan dashboard lokal

Untuk akses dari perangkat lain dalam jaringan lokal yang sama, jalankan:

```powershell
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Buka `http://localhost:8000/` pada komputer host. Audiens di jaringan yang
sama dapat membuka `http://<IP-LAN-komputer-host>:8000/`; gunakan
`http://<IP-LAN-komputer-host>:8000/admin` untuk mode Admin/Operator.
Firewall komputer host harus mengizinkan koneksi masuk pada port 8000 di
jaringan presentasi. Kedua mode menampilkan badge
`DATA SIMULASI (NON-OPERASIONAL POLTRADA BALI)`.

Mode `--host 0.0.0.0` membuat layanan dapat dijangkau dari jaringan, bukan
hanya komputer host. `/admin` dan endpoint reset/override belum dilindungi
autentikasi; jalankan hanya pada jaringan presentasi tepercaya. Jangan
meneruskan port ini langsung ke internet atau mempublikasikan aplikasi apa
adanya. Untuk tautan demo publik, gunakan deployment terisolasi dengan data
simulasi saja, HTTPS, dan lapisan autentikasi/akses yang melindungi endpoint
Admin. Aplikasi ini tidak terhubung ke kamera, palang, pembayaran, atau
perangkat fisik.

Panel ANPR memanggil preset `/api/anpr/presets` dan scan
`POST /api/anpr/scan`; kebijakan teknologi tersedia melalui tombol Kebijakan
ANPR. UI Admin menyediakan daftar whitelist, kontrol operator, mode offline,
ekspor CSV audit (`/api/audit-logs/export.csv`), JSON audit
(`/api/audit-logs`), ringkasan rekonsiliasi (`/api/admin/reconciliation`), dan
reset demo. Pemisahan antarmuka ini bukan autentikasi atau kontrol akses
untuk produksi; aplikasi hanya untuk presentasi simulasi.

Pada halaman Gerbang/User, In-Gate dan Out-Gate memiliki selector sivitas
whitelist dan kendaraan tamu tersendiri, input plat/token untuk data simulasi,
serta palang virtual dengan animasi dan status masing-masing. Sivitas
divalidasi melalui preset ANPR arah masuk/keluar; kendaraan tamu membuka
palang hanya setelah transaksi masuk atau keluar yang valid. Penolakan
menampilkan `STAY_CLOSED` beserta alasannya. Event audit transaksi dan ANPR
menyimpan `gate_lane`, `gate_action`, serta label
`DATA SIMULASI (NON-OPERASIONAL POLTRADA BALI)`.
Factory
`create_app(db_path, vehicles_json_path)` tersedia untuk mengisolasi
database dan dataset saat pengujian. endpoint JSON utama berada di
`/api/health`, `/api/status`, `/api/vehicles`, `/api/gate/entry`,
`/api/gate/exit`, `/api/lost-ticket/resolve`, `/api/gate/override`,
`/api/offline/mode`, `/api/offline/sync`, `/api/anpr/presets`,
`/api/anpr/scan`, `/api/admin/reset-demo`, dan `/api/audit-logs`.
Simulasi ANPR memakai preset deterministik dan tidak mengakses kamera atau
perangkat fisik; whitelist sivitas disimpan terpisah dari kendaraan tamu.

### Alur presentasi 5 menit

1. **0:00–1:00 — Batasan demo:** tunjukkan label simulasi, kuota 15 sivitas /
   10 tamu, kapasitas 25, serta jelaskan bahwa tidak ada hardware atau OCR
   kamera nyata.
2. **1:00–2:00 — Whitelist:** pada `/`, jalankan preset Sivitas Whitelist dan
   tunjukkan OCR, confidence, verifikasi whitelist, AUTO-OPEN, sesi, dan
   audit.
3. **2:00–3:00 — Keputusan penolakan:** jalankan preset Tamu Non-Whitelist
   dan Plat Low Confidence; tunjukkan bounding box merah/kuning, gerbang
   tetap tertutup, dan catatan audit.
4. **3:00–4:00 — Tamu dan operator:** demonstrasikan satu alur QR masuk/keluar,
   kemudian buka `/admin` untuk melihat kuota, status rekonsiliasi, serta
   ekspor CSV/JSON audit.
5. **4:00–5:00 — Kebijakan dan reset:** buka ringkasan kebijakan ANPR,
   jelaskan human-in-the-loop dan batas retensi data simulasi, lalu reset demo
   dan pastikan rekonsiliasi kembali selaras.

### Matriks uji PRD Bab 6

Suite penerimaan eksplisit ada di `tests/test_prd_v4_matrix.py` dan dijalankan
dengan `python -m pytest -q`:

| Kelompok | Cakupan |
| --- | --- |
| TC-01–TC-07 | Sivitas masuk/keluar, tamu QR, duplikasi, 25 slot penuh, tiket hilang, mode offline, manual override |
| NEG-01–NEG-05 | Format plat, operator/alasan, ghost exit, kuota 10 tamu, tiket hilang tidak eligible |
| ANPR-01–ANPR-04 | Sivitas whitelist masuk/keluar, tamu non-whitelist, confidence di bawah 85% |

Tes juga membandingkan jumlah sesi `IN_PARK`, okupansi API, dan saldo audit
transaksi sejak reset terakhir, lalu memeriksa ekspor CSV dan JSON. Untuk
kompatibilitas API yang sudah diuji pada fase sebelumnya, kuota kategori penuh
tetap memakai HTTP 403 / `QUOTA_FULL`; kapasitas keseluruhan penuh memakai
HTTP 409 / `AREA_FULL`.

Jalankan semua pengujian dengan `python -m pytest -q`.

## Status QC Tahap Akhir — 3 Desember 2026

Role-Play 12 Kendaraan (`RP-01`–`RP-12`) lulus pada database SQLite sementara
yang dibersihkan setelah pengujian. Cakupan mencakup sivitas whitelist masuk
dan keluar, duplikasi, penolakan non-whitelist dan low-confidence, transaksi
tamu, tarif/denda simulasi, kuota tamu 10/10, kapasitas 25/25, override,
validasi operator/alasan, serta reset terkendali. Seluruh hasil, transaksi,
tarif, dan keluaran uji berlabel
`DATA SIMULASI (NON-OPERASIONAL POLTRADA BALI)`.

Rekonsiliasi setelah reset: `reconciled = true`,
`current_occupied = 0`, `active_session_count = 0`, dan
`audit_net_occupied_since_reset = 0`. Bukti ekspor terbaru tersimpan di:

- `exports/pytest-results.txt`
- `exports/audit_trail_snapshot.json`
- `exports/audit_trail_snapshot.csv`
- `exports/reconciliation_snapshot.json`

Rute `/admin` belum memiliki autentikasi produksi. Jalankan hanya pada
jaringan presentasi tepercaya (trusted LAN); jangan ekspos langsung ke
internet. Video yang ada dibuat sebelum antarmuka dual-gate terbaru. File
`Video_Demo_SCPS_2403030_Pranado.mp4` perlu direkam ulang agar memperlihatkan
antarmuka In-Gate dan Out-Gate terbaru.
