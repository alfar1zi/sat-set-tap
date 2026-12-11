# Roadmap & Pengembangan Lanjutan

> Daftar fitur yang sedang atau akan dikembangkan di luar inti sistem saat ini.

---

## NFC Self-Registration *(In Progress)*

Peserta dapat mendaftarkan e-KTP mandiri dari HP masing-masing tanpa perlu datang
ke booth registrasi H-1.

### Flow

```mermaid
flowchart LR
    Panitia["Panitia share link"] --> Peserta["Peserta buka di Chrome Android"]
    Peserta -->|"tap e-KTP ke belakang HP"| NFC["Web NFC API membaca UID"]
    NFC --> Form["Isi nama lalu submit"]
    Form --> API["POST /api/register/nfc"]
    API --> Redis[(Redis: peserta terdaftar)]
    Redis --> Event["Hari-H: tinggal tap di gate"]
```

### Stack

- Web NFC API (Chrome Android 89+)
- PWA — tidak perlu install aplikasi
- Endpoint baru: `POST /api/register/nfc`
- Token registrasi untuk validasi peserta yang berhak daftar

### Keunggulan

- Tidak ada antrean di booth H-1
- Panitia tidak perlu standby di registration station
- Peserta bisa daftar kapan saja sebelum hari event

### Keterbatasan

- iOS tidak support Web NFC (restriksi Apple)
- Hanya bisa di Chrome Android 89+

### Status

Dalam pengembangan.

---

## Gate Masuk / Keluar *(Direncanakan — belum dikerjakan)*

### Masalah

Sistem saat ini hanya punya satu jenis kejadian: **masuk**. Setiap tap dianggap
masuk dan memotong satu token (`redis_handler.py:store_tap`). Tidak ada arah,
tidak ada state "sedang di dalam", dan key `gate:uid:seen` yang didokumentasikan
di `redis_handler.py:9` tidak pernah ditulis — hanya dihapus saat flush event.

Konsekuensinya:

- `token_max = 2` berarti boleh **masuk dua kali**, bukan datang lalu pulang
- Tap untuk pulang tercatat sebagai masuk kedua dan memotong token
- Dashboard menampilkan "total pernah masuk", bukan "orang yang masih di lokasi"
- Panitia tidak punya angka kapasitas real-time

Dokumentasi yang ada memang menyebut kuota **masuk** (`docs/security.md:39`,
`docs/deployment.md:111`), jadi ini bukan bug — ini fitur yang belum ada.

### Desain

Byte 7 pada packet sudah dialokasikan sebagai `Reserved (0x00)` di
`docs/packet-format.md`, jadi tidak perlu mengubah ukuran packet.

```
pkt[7] = 0  → MASUK   : potong token, masukkan UID ke gate:inside
pkt[7] = 1  → KELUAR  : TIDAK potong token, keluarkan UID dari gate:inside
```

Gate yang menghadap ke luar di-flash dengan:

```c
#define GATE_DIRECTION 1   // 0 = masuk (default), 1 = keluar
```

lalu `pkt[7] = GATE_DIRECTION` di `buildTapPacket`.

### Perubahan yang dibutuhkan

| File | Perubahan |
|---|---|
| `firmware/gate_node/gate_node.ino` | `#define GATE_DIRECTION`, isi `pkt[7]` di `buildTapPacket` |
| `raspi/receiver/packet.py` | `GatePacket.direction` dari byte 7 |
| `raspi/receiver/redis_handler.py` | `store_tap` bercabang masuk/keluar; `gate:inside` set |
| `raspi/receiver/receiver.py` | log `[MASUK]` / `[KELUAR]` |
| `raspi/backend/services/gate_service.py` | `inside_count` dari `SCARD gate:inside` |
| `raspi/frontend` | kartu "Sedang di dalam: N" |

### Aturan yang harus dipegang

- Tap **keluar** oleh UID yang tidak ada di `gate:inside` → tolak (`denied_not_inside`),
  jangan potong token
- Tap **masuk** memotong token seperti sekarang; `token_max = 1` sudah cukup
  kalau keluar gratis
- Anomali `TAILGATING` (UID sama < 30 detik) tetap berlaku, tapi **hanya untuk
  arah yang sama** — tap masuk lalu tap keluar 10 detik kemudian bukan tailgating
- `flush-event` harus mengosongkan `gate:inside` juga

### Kompatibilitas

Gate lama yang belum di-flash mengirim byte 7 = `0x00` = MASUK, jadi perilaku
lama tetap jalan. Tidak ada packet yang berubah arti secara diam-diam.

### Uji penerimaan

1. Masuk → `allowed`, token 3→2, UID ada di `gate:inside`
2. Keluar → `checkout`, token tetap 2, UID hilang dari `gate:inside`
3. Keluar tanpa pernah masuk → `denied_not_inside`
4. Masuk dua kali berturut (belum keluar) → `denied_already_inside`
5. Dua gate masuk bersamaan dengan satu token → hanya satu `allowed` (sudah
   dijamin `_consume_token` WATCH/MULTI)

---

## Ide Lanjutan Lainnya

- Autentikasi dashboard (login panitia/admin) untuk deployment publik
- Logging & monitoring terpusat
- Ekspor laporan event otomatis (PDF/Excel)