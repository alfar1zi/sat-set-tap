# Dashboard

> Dokumentasi fitur dashboard web Sat Set Tap — terdiri dari dua tampilan utama:
> **Ops View** (untuk operator gate) dan **Data View** (untuk panitia/admin).

Dashboard di-serve langsung oleh backend FastAPI
(`app.mount("/", StaticFiles(directory="frontend", html=True))`) — tidak perlu
menjalankan frontend terpisah.

---

## Struktur Halaman

```mermaid
flowchart LR
    Root["/ (Ops View)"] --> WS["WebSocket /ws"]
    Data["/data.html (Data View)"] --> WS
    WS -->|snapshot setiap 1 detik| Update["Live update stats, anomaly, network, forecast"]
```

---

## Ops View (`/`)

Untuk **operator gate** — monitoring realtime dari jarak jauh.

| Fitur | Keterangan |
|-------|------------|
| Stats realtime | Terdaftar, sudah masuk, total tap, total keluar, gate online |
| Security Monitor | 4 jenis anomali: TAILGATING, UNKNOWN_FLOOD, RAPID_CROSS_GATE, GATE_SILENT |
| Network Status | Latency + RSSI signal bars per gate |
| Gate Cards | Status online/offline, total tap, lockdown control |
| Chart | Tap per menit (diterima/ditolak) dan latensi proses per gate |
| Alur RX / TX | Jejak lengkap tap: RX receiver, keputusan, TX balasan, log gateway |
| Log Tap | Keputusan masuk/keluar/ditolak/retry per tap |

### Log Receiver & Transmit (`#flow`)

Tab **Alur RX / TX** membaca list Redis `gate:trace` (disimpan receiver,
capped 2000 entri, 300 terbaru dikirim di snapshot WebSocket). Setiap
transaksi memiliki `trace_id` yang sama dari RX sampai TX:

| Stage | Arti |
|-------|------|
| `RX` | Paket diterima dari serial gateway; gagal parse/CRC juga dicatat (`ok:false`) |
| `GATEWAY` | Baris debug gateway (`[RXLoRa]`, `[TX_START]`, `[TXGate]`, `[DBG]`) |
| `DECISION` | Keputusan server: `allowed`, `denied_*`, `exit`, `duplicate` + `outcome` |
| `TX` | `RESP:*` benar-benar ditulis ke serial gateway (`tx_ok` true/false) |
| `HEARTBEAT` / `SERIAL` | Heartbeat gate dan kejadian buka-ulang serial |

Endpoint REST: `GET /api/trace?limit=200`.

### Waktu

Semua waktu kanonik disimpan sebagai epoch milidetik (`ts_ms`) di
`gate:log` dan `gate:trace`; `analytics` menyertakan `labels_ms`. Browser
memformat ke timezone **perangkat pengguna** (Windows/Linux/macOS), bukan
menyalin jam dinding Raspberry Pi. Entri lama tanpa `ts_ms` dikonversi
backend memakai timezone server (Asia/Jakarta). Agar akurat, jam Pi harus
tersinkron NTP (`timedatectl show -p NTPSynchronized` = `yes`).

---

## Data View (`/data.html`)

Untuk **panitia/admin** — manajemen data dan kontrol penuh.

| Tab | Fitur |
|-----|-------|
| Peserta | Tabel semua UID + search + filter (Semua/Masuk/Belum/Token Habis) |
| Peserta | Import CSV massal, Export peserta, Manual Check-In, Revoke UID |
| Event Log | 1000 entri terakhir + filter status + filter gate + Export log |
| Kontrol | Flush Event (ketik `RESET_LOG`) + Flush Semua (ketik `HAPUS_SEMUA`) |
| Kontrol | Lockdown/Unlock semua gate + status per gate |

---

## Alur Data WebSocket

```mermaid
sequenceDiagram
    autonumber
    participant UI as Dashboard (Browser)
    participant WS as /ws (backend)
    participant Redis as Redis
    participant SV as gate_service / anomaly / predictor

    UI->>WS: koneksi WebSocket
    loop setiap 1 detik
        SV->>Redis: get_stats, analytics, anomaly, network
        SV->>Redis: get_forecast (predictor)
        SV->>WS: payload snapshot
        WS->>UI: broadcast snapshot
        UI->>UI: render Ops View / Data View
    end
```

---

## Manual Check-In

Dari Data View → tab Peserta, panitia bisa melakukan check-in manual dengan endpoint
`POST /api/register/{uid}/checkin`. Berbeda dengan tap normal, event ini ditandai
`manual: true` di log sehingga bisa diaudit (lihat `raspi/backend/routes/participants.py`).

---

## File Terkait

| Path | Isi |
|------|-----|
| `raspi/frontend/index.html` | Ops View |
| `raspi/frontend/data.html` | Data View |
| `raspi/frontend/style.css` | Styling (dark/light mode) |
| `raspi/frontend/app.js` | WebSocket, fetch, render |
| `raspi/backend/routes/websocket.py` | Endpoint `/ws` + broadcast loop |
| `raspi/backend/routes/stats.py` | Endpoint `/api/stats`, `/api/analytics`, `/api/network` |