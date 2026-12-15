# Runbook Operasi — Demo & Acara

> Panduan mandiri untuk menyalakan sistem, melihat tap masuk di dashboard,
> dan menangani masalah sendiri saat demo. Semua perintah di sini sudah
> dijalankan dan diverifikasi di perangkat nyata.

---

## Alur sistem (dipakai saat menjelaskan ke penonton)

Penting: **gate tidak dibuka oleh Raspberry Pi secara langsung.** Pi memutuskan,
lalu keputusannya dikirim balik ke gate lewat LoRa, dan gate yang menggerakkan servo.
Tanpa jalur balik, pintu tidak terbuka.

```
 ORANG TAP KTP
      │
      ▼
 [GATE NODE]  PN532 baca UID → kirim TAP_REQ (LoRa, hop=3)
      │
      ├──────────────► (langsung, kalau jarak dekat)
      │
      ├──► [RELAY A] ──┐  hop 3→2
      └──► [RELAY B] ──┤  hop 3→2
                       ▼
                  [GATEWAY]  terima LoRa → kirim ke Pi lewat kabel USB
                       │
                       ▼
                 [RASPBERRY PI]  receiver.py
                       │  cek Redis:
                       │   • kartu terdaftar?
                       │   • kuota tersisa?
                       │   • gate sedang lockdown?
                       │   • paket ini retry dari tap yang sama?
                       ▼
                  putuskan ALLOW / DENY
                       │
             ┌─────────┴─────────┐
             ▼                   ▼
      simpan ke Redis       kirim RESP balik
             │            gateway → LoRa → relay → GATE NODE
             │                   │
             ▼                   ▼
      backend + dashboard   servo bergerak
      (WebSocket 1 detik)   (hanya kalau ALLOW)
```

Waktu nyata satu tap: **±0,3–1 detik** untuk keputusan, lalu servo bergerak
3 detik. Kalau respons tidak sampai, gate mencoba ulang 2× (total ±17 detik
bila gateway benar-benar tidak menjawab). Retry ini **tidak** memotong kuota
dua kali — receiver mengenali paket ulangan.

Relay bersifat opsional. Untuk demo satu ruangan, gate bisa langsung ke gateway.

---

## 1. Alamat akses

| Yang diakses | Alamat |
|---|---|
| Dashboard | `http://satsetpi.local:8080` |
| Dashboard (cadangan, kalau mDNS gagal) | `http://192.168.0.110:8080` |
| SSH | `ssh pi@satsetpi.local` |

Laptop harus di jaringan WiFi yang sama (`TP-Link_BD7E`). IP Pi **statis**
(`192.168.0.110`), jadi tidak berubah walau router restart.

Kalau `satsetpi.local` tidak resolve di laptop lain:

```bash
# Windows: pastikan Bonjour terpasang, atau langsung pakai IP
ping 192.168.0.110
```

Dashboard **live** — data masuk lewat WebSocket, bukan refresh manual.
Perubahan terlihat maksimal 1 detik setelah tap. Label di kanan atas
hijau bertuliskan `live` = tersambung; `reconnecting...` = WebSocket putus.

Kalau tertulis `reconnecting...` padahal Pi dan WiFi normal, penyebabnya
library WebSocket tidak terpasang, bukan jaringan:

```bash
journalctl -u satset-dashboard --since "-5 min" | grep -i websocket
# kalau muncul "No supported WebSocket library detected":
sudo /home/pi/sat-set-tap/.venv/bin/pip install "uvicorn[standard]"
sudo systemctl restart satset-dashboard
```

Uji cepat tanpa browser — harus mengembalikan `101 Switching Protocols`:

```bash
curl -s -i -H "Connection: Upgrade" -H "Upgrade: websocket" \
  -H "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==" \
  -H "Sec-WebSocket-Version: 13" \
  http://localhost:8080/ws | head -1
```

---

## 2. Menyalakan sistem

Urutan tidak terlalu kritis, tapi ini yang paling mudah didiagnosis.

### 2.1 Raspberry Pi

```bash
# colok power. Tunggu 60 detik.
# Cek dari laptop:
curl -s -o /dev/null -w "%{http_code}\n" http://satsetpi.local:8080/
# harus 200
```

Tiga service menyala otomatis (`enabled`, terverifikasi):

| Service | Fungsi | Perintah cek |
|---|---|---|
| `redis-server` | penyimpanan data | `systemctl is-active redis-server` |
| `satset-dashboard` | web + API, port 8080 | `systemctl is-active satset-dashboard` |
| `satset-receiver` | baca serial gateway → Redis | `systemctl is-active satset-receiver` |

Tidak ada yang perlu dijalankan manual.

### 2.2 Gateway

Colok gateway ke **port USB yang sudah dilabeli GATEWAY** di Pi.

```bash
ls -l /dev/sat-set-tap-gw      # harus menunjuk ttyUSB0
systemctl status satset-receiver
```

Kenapa harus port itu: aturan udev mengikat symlink ke port fisik
(`1-1.1`). Gateway dan Relay A sama-sama memakai chip CH340 tanpa serial
number unik, jadi port fisik satu-satunya pembeda. Kalau gateway dicolok
ke port lain, `/dev/sat-set-tap-gw` tidak muncul dan receiver menunggu
60 detik lalu gagal.

Kalau gateway dipindah port, ubah `KERNELS=="1-1.1"` di
`/etc/udev/rules.d/99-sat-set-tap-gateway.rules` sesuai port baru
(lihat `udevadm info -a -n /dev/ttyUSB0 | grep KERNELS`).

### 2.3 Gate node, Relay A, Relay B

Kasih power masing-masing (adaptor 5V). Tidak ada yang perlu disambung ke Pi.

| Perangkat | Yang perlu dipastikan |
|---|---|
| Gate Node | PN532 dan LoRa terpasang, servo bergerak saat tap |
| Relay A / Relay B | power 5V, antena LoRa terpasang |
| Gateway | antena LoRa terpasang |

Relay **opsional** untuk demo jarak dekat — gate bisa langsung ke gateway.
Pakai relay kalau jarak gate jauh dari Pi.

---

## 3. Memastikan sistem siap sebelum demo

Jalankan tiga pemeriksaan ini. Kalau ketiganya benar, tap pasti sampai.

```bash
# 1. Service hidup
systemctl is-active redis-server satset-dashboard satset-receiver
# harapan: active / active / active

# 2. Gateway terbaca
ls -l /dev/sat-set-tap-gw

# 3. Gate terlihat online (heartbeat tiap 30 detik)
curl -s localhost:8080/api/stats | python3 -m json.tool
# harapan: "online_gates": 1 (atau lebih), "locked": false
```

Kalau `online_gates: 0` → gate belum mengirim heartbeat. Cek power gate
dan jarak/antena LoRa.

Kalau `locked: true` → gate sedang terkunci. Lihat bagian 6.

---

## 4. Melihat tap masuk — tiga cara

### Cara 1: dashboard (untuk ditunjukkan ke penonton)

Buka `http://satsetpi.local:8080`. Saat kartu ditempel:

- **ticker** di atas menampilkan `G1 ALLOW` atau `G1 DENY`
- kartu **Total Tap** bertambah
- kartu **Sudah Masuk** bertambah (hanya kalau status `allowed`)
- **log** menerima baris baru

Ini yang paling jelas untuk demo.

### Cara 2: API (tanpa buka browser)

```bash
# 5 tap terakhir
curl -s "localhost:8080/api/log?limit=5" | python3 -m json.tool

# ringkasan angka
curl -s localhost:8080/api/stats | python3 -m json.tool
```

Field penting di `/api/log`: `gate_id`, `ktp_uid`, `status`, `timestamp`,
`rssi`, `token_left`.

### Cara 3: journal receiver (paling detail, ada RSSI)

```bash
journalctl -u satset-receiver -f
```

Baris yang muncul saat tap:

```
[18:41:21] INFO ✓ MASUK    | Gate 1 | UID: 51751407 | Masuk — token sisa: 0/1 | RSSI: -88
[18:41:27] INFO ↺ RETRY    | Gate 1 | UID: 51751407 | Packet retry — sudah diproses (allowed)
[18:42:06] INFO ✗ TOKEN HS | Gate 1 | UID: 51751407 | Token habis
```

Arti status:

| Status | Arti |
|---|---|
| `✓ MASUK` | kartu terdaftar, kuota tersedia → pintu dibuka |
| `✗ TOKEN HS` | kartu terdaftar tapi kuota habis → ditolak |
| `✗ TDK DFTR` | kartu belum terdaftar → ditolak |
| `↺ RETRY` | paket ulangan dari gate, sudah diproses, **tidak** memotong kuota |
| `🔒 LOCKDOWN` | gate dikunci karena anomali |

---

## 5. Membuktikan relay bekerja saat demo

Relay tidak punya layar. Cara membuktikannya: gateway mencetak `[DEDUP]`
karena menerima paket yang sama dua kali — sekali langsung dari gate,
sekali dari relay.

```bash
# hentikan receiver supaya port serial bebas
sudo systemctl stop satset-receiver

# WAJIB set baud dulu — tanpa ini cat menghasilkan sampah,
# karena baud default tty bukan 115200
sudo stty -F /dev/sat-set-tap-gw 115200 raw -echo
sudo timeout 70 cat /dev/sat-set-tap-gw | grep -aE "RX|DEDUP"

sudo systemctl start satset-receiver
```

Keluaran yang menandakan relay aktif:

```
# [RX←LoRa] gate:1 uid:01000000 hop:3 rssi:-87
# [DEDUP] UID:01000000 skip
```

Satu `[DEDUP]` per heartbeat = satu relay dalam jangkauan.
Dua baris `[DEDUP]` = dua relay.

> Jangan lupa `systemctl start satset-receiver` setelah selesai. Selama
> receiver berhenti, tap tidak tercatat dan gate akan menunggu balasan.

---

## 6. Kalau ada masalah

Tabel ini dari kejadian nyata selama bring-up, bukan tebakan.

| Gejala | Penyebab | Perbaikan |
|---|---|---|
| Dashboard tidak terbuka | Pi mati atau beda jaringan | `ping 192.168.0.110` |
| Dashboard terbuka, semua angka 0, gate tidak online | gateway tidak tercolok / gate mati | `ls -l /dev/sat-set-tap-gw`, cek power gate |
| Dashboard bertuliskan `reconnecting...` terus, angka tidak berubah sendiri | library `websockets` tidak terpasang | `pip install "uvicorn[standard]"` di venv lalu restart dashboard |
| `satset-receiver` status `activating` berulang | `/dev/sat-set-tap-gw` tidak ada | colok gateway ke port GATEWAY |
| Tap tidak muncul sama sekali, heartbeat tetap masuk | **gate dalam keadaan locked** | lihat "Unlock" di bawah |
| Tap muncul `✗ TOKEN HS` padahal baru sekali | kuota kartu sudah habis dari tes sebelumnya | reset kuota (lihat bawah) |
| Tap muncul `✗ TDK DFTR` | kartu belum didaftarkan | daftarkan dulu |
| Tap tercatat dua kali untuk satu tempelan | seharusnya tidak terjadi lagi | cek versi: `grep -c dedup /home/pi/sat-set-tap/raspi/receiver/redis_handler.py` harus ≥1 |
| Servo tidak bergerak, tapi `✓ MASUK` muncul | servo kurang daya / kabel sinyal lepas | cek 5V servo terpisah dari ESP32 |

### Unlock gate

Lockdown otomatis sekarang punya masa berlaku 5 menit dan sembuh sendiri.
Lockdown manual bertahan sampai dibuka.

```bash
# buka satu gate
curl -X POST localhost:8080/api/unlock/1

# buka semua gate
curl -X POST localhost:8080/api/unlock/0
```

### Reset kuota kartu

```bash
# lihat kuota
redis-cli hget gate:registered:51751407 token_left
redis-cli hget gate:registered:51751407 token_max

# isi ulang ke maksimum
redis-cli hset gate:registered:51751407 token_left 1
```

### Melihat semua peserta terdaftar

```bash
curl -s "localhost:8080/api/register?limit=500" | python3 -m json.tool
```

### Melihat anomali

```bash
redis-cli keys "gate:anomaly:active:*"
```

Anomali ini berlaku 10 menit lalu hilang sendiri; tidak perlu dihapus manual.

### Restart semuanya

```bash
sudo systemctl restart redis-server satset-dashboard satset-receiver
sleep 5
systemctl is-active redis-server satset-dashboard satset-receiver
```

---

## 7. Mendaftarkan kartu baru

Registrasi dilakukan di Registration Station (Arduino Uno + PN532),
terpisah dari gate.

```bash
cd /home/pi/sat-set-tap/raspi
source ../.venv/bin/activate
python3 receiver/registration_station.py --serial /dev/ttyACM0 --tokens 1
```

`--tokens 1` = satu kartu boleh masuk satu kali (sesuai keputusan event
satu-gate). Tempelkan kartu satu per satu; setiap penempatan menghasilkan
satu `UID`.

Untuk banyak kartu sekaligus, siapkan CSV dengan kolom `uid,name,token_max`
lalu unggah lewat dashboard, atau:

```bash
curl -F "file=@peserta.csv" localhost:8080/api/register/import
```

Kalau `token_max` dikosongkan, nilainya diambil dari `TOKEN_DEFAULT` di
`/home/pi/sat-set-tap/raspi/backend/.env` (sekarang `1`).

---

## 8. Mematikan dengan benar

```bash
sudo poweroff
```

Tunggu sampai LED hijau **mati total** (sekitar 10–20 detik), baru cabut power.

Jangan cabut power langsung saat sistem masih hidup: partisi FAT
(`/boot/firmware`) tidak punya journal, sehingga penanda "kotor" tertinggal
dan Pi bisa gagal boot. Kalau itu terjadi, kartu SD harus diperbaiki dari
laptop dengan `fsck.fat`.

---

## 9. Kalau Pi sama sekali tidak muncul di jaringan

1. Cek LED hijau:
   - berkedip tidak teratur → Pi hidup, masalah jaringan
   - mati / nyala diam → tidak boot
   - kedip 4× lalu jeda → firmware tidak menemukan `start4.elf`
2. Kalau tidak boot: cabut power, tarik kartu SD **setelah** power lepas,
   colok ke laptop, periksa dengan `fsck.fat -n` (hanya baca) lalu
   `sudo fsck.fat -a` (perbaiki).
3. Jangan lupa `udisksctl unmount -b /dev/sdb1` sebelum mencabut kartu
   dari laptop.

## Addendum sesi bring-up terakhir (2026-12-15)

> Di luar isi utama di atas bila bertentangan, bagian ini yang berlaku.

**Kata sandi sudo Pi tidak ditulis di repo.** Pegang dari password manager operator; bila pernah terekspos, rotasi segera via `passwd` di Pi. Jangan coba-coba kata sandi lain berulang kali: percobaan salah hanya menambah delay login (sudo/sshd). Image ini tidak memasang `pam_faillock`.

**Receiver berjalan sebagai unit systemd `satset-receiver` (aktif).** Bila unit tidak aktif tetapi ada proses manual (`ps aux | grep receiver`), matikan proses manual itu dulu sebagai user pi (`kill <pid>`), lalu `sudo systemctl start satset-receiver`. Start manual darurat: `cd ~/sat-set-tap/raspi && setsid nohup .venv/bin/python3 receiver/receiver.py --serial /dev/sat-set-tap-gw >/tmp/receiver_manual.log 2>&1 &` — port serial tidak boleh dipakai dua proses.

**Gateway boleh cabut-colok.** Receiver membuka ulang `/dev/sat-set-tap-gw` sendiri setelah putus (bukti: heartbeat mengalir lagi ≤35 detik setelah dicolok ulang, tanpa restart). Syarat: gateway tetap di port fisik Pi yang sama (symlink udev dipatok ke path port itu).

**Cooldown tap 30 detik ada di gate, bukan server.** Tap ulang UID yang sama di gate yang sama dalam 30 detik ditahan firmware gate secara lokal (LED merah, packet tidak dikirim). Tap yang tidak tercatat di Pi sama sekali hampir selalu ini — tunggu 30 detik sejak tap terakhir di gate itu, bukan sejak tap keluar.

**Keluar mengembalikan kuota.** `store_exit` mengembalikan `token_left` sampai `token_max`. Siklus masuk → keluar → masuk bekerja; kartu yang masih di dalam tetap tidak bisa dipakai orang kedua (token 0 selama di dalam).
