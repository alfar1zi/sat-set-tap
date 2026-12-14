# Studi Kasus: Sat Set Tap

## Sistem tap KTP offline untuk akses acara

**Platform:** Raspberry Pi 4 + ESP32 (Gateway, Relay A/B, Gate Node) + Arduino Uno (Registrasi)
**Tanggal pengukuran:** 14 Desember 2026
**Status:** Prototipe terverifikasi pada perangkat fisik; kapasitas skala besar masih model

---

## Ringkasan

Sat Set Tap adalah sistem kontrol akses acara yang membaca KTP (e-KTP, MIFARE ISO14443A)
di gate, memutuskan boleh-masuk atau tidak **di Raspberry Pi lokal**, lalu membuka palang
servo. Semua komunikasi antarperangkat memakai LoRa 433 MHz. Sistem **tidak membutuhkan
internet** sama sekali: keputusan dibuat di Pi, dan dashboard hanya butuh jaringan lokal.

Laporan ini memisahkan tiga hal yang sering dicampur:

| Jenis | Arti |
|---|---|
| **Terukur** | Diambil dari perangkat fisik atau benchmark nyata pada sesi ini |
| **Dimodelkan** | Dihitung dari rumus fisik (airtime, link budget) dengan parameter yang terdokumentasi |
| **Belum diuji** | Masih hipotesis; harus diuji di lapangan sebelum dipakai |

---

## 1. Arsitektur

```
  KTP  ->  GATE NODE (ESP32 + PN532 + servo)
               | LoRa hop 3
               v
           RELAY A / RELAY B (ESP32 + LoRa)
               | LoRa hop 2 (failover: B batal kalau dengar A)
               v
           GATEWAY (ESP32 + LoRa)
               | USB serial
               v
       RASPBERRY PI (Redis + receiver + dashboard)
               | LoRa balik: RESP_OK / RESP_DENY / UNLOCK
               v
           GATE NODE -> servo membuka
```

Yang sering terlewat: **gate tidak dibuka oleh Pi secara langsung**. Pi memutuskan, lalu
perintahnya dikirim balik lewat LoRa ke gate. Kalau jalur balik putus, servo tidak bergerak
walaupun keputusan di Pi sudah "boleh".

---

## 2. Kapasitas Radio (LoRa)

### 2.1 Airtime terukur dari rumus Semtech

Penting: yang dipancarkan **bukan 12 byte**, melainkan 24 karakter hex (ASCII),
karena firmware mengubah paket ke hex lalu `LoRa.print` (`gate_node.ino:174-180,462`).
Itu 24 byte di udara. Preamble 8, coding rate 4/5. Airtime dihitung eksak:

| Konfigurasi | Airtime | Paket/detik | Paket/menit |
|---|---:|---:|---:|
| SF7 BW125 | 56,6 ms | 17,7 | 1060 |
| **SF9 BW125 (dipakai)** | **205,8 ms** | **4,9** | **292** |
| SF10 BW125 | 370,7 ms | 2,7 | 162 |
| SF12 BW125 | 1482,8 ms | 0,7 | 40 |

Angka ini memakai Low Data Rate Optimization (DE) yang benar (aktif hanya SF11-SF12
pada BW125) dan **CRC radio dimatikan**, karena firmware tidak pernah memanggil
`LoRa.enableCrc()`. CRC aplikasi dua byte sudah ada di dalam 24 karakter hex.

Catatan jujur: perkiraan awal ~206 ms untuk SF9 hampir tepat (205,8 ms). Dua versi
yang pernah salah: 165 ms (menganggap payload 12 byte, padahal yang dikirim 24 karakter
hex) dan 247,8 ms (menganggap DE aktif di SF9 dan CRC radio menyala). 12 byte hanya ukuran
paket biner sebelum dikonversi.

### 2.2 Kenapa "paket/detik" bukan "orang/detik"

Satu tap butuh **dua** transmisi: request dari gate dan balasan dari Pi. Jadi kapasitas orang
kira-kira setengah dari angka paket:

| Lalu lintas | Kapasitas ideal |
|---|---|
| Gate langsung ke gateway, SF9 | ~2,4 tap/detik (~146/menit) |
| Lewat satu relay (empat frame) | ~1,2 tap/detik (~73/menit) |
| Gate langsung, SF7 | ~6,5 tap/detik (~388/menit) |

Angka ini **batas atas**; retry, heartbeat, tabrakan, dan waktu orang melewati palang belum
masuk.

---

## 3. Kapasitas Komputasi (Raspberry Pi)

### 3.1 Latency snapshot dashboard

Dashboard memperbarui tiap 1 detik. Setiap pembaruan harus membaca status seluruh peserta.
Awalnya ini dipindai per peserta, dan itu terukur **memakan lebih dari separuh siklus**:

| Peserta | Sebelum optimasi | Sesudah |
|---:|---:|---:|
| 1.000 | 150 ms | 7,4 ms |
| 3.000 | 446 ms | 7,5 ms |
| 5.000 | 753 ms | 7,5 ms |
| 10.000 | — | 7,5 ms |

Setelah diganti dengan counter O(1) dan indeks gate, biaya snapshot **tidak lagi tumbuh** dengan
jumlah peserta. Ini terukur di Pi 4.

### 3.2 Throughput pemrosesan tap

Uji end-to-end lewat PTY nyata (simulator -> serial virtual -> receiver -> Redis), 0% loss:

| Target | Tercapai | Loss |
|---:|---:|---:|
| 5/s | 5/s | 0% |
| 60/s | 60/s | 0% |
| 200/s | 200/s | 0% |
| 800/s (target) | ~161/s | 0% |

Artinya jalur Python di Pi sanggup **~160 tap/detik**. Ini jauh di atas kapasitas radio, jadi
**radio adalah batasnya, bukan Pi**.

---

## 4. Jangkauan Radio

> Versi lengkap dan terkalibrasi ada di `STUDI-KASUS.docx` (Tabel III.3a dan III.3b).
> Angka di bawah ringkasan singkatnya; DOCX adalah acuan.

### 4.1 Mengapa RSSI terukur tidak bisa dipakai menghitung jarak

RSSI yang tercatat di perangkat (−81 sampai −89 dBm) **tidak dapat** dikonversi ke jarak,
karena dua hal: jarak saat pengukuran tidak pernah direkam, dan pengukuran itu dilakukan pada
firmware lama dengan daya 17 dBm, sedangkan firmware sekarang 12 dBm. Konversi dari angka itu
selalu menghasilkan jarak yang terlalu optimistis.

### 4.2 Kalibrasi dari literatur

Titik acuan dipakai dari pengukuran pihak lain yang mencatat jarak dan daya: Kusuma dkk. (2024,
TELKA) mengukur RSSI **−109 dBm pada 2,5 km** dengan SX1278 433 MHz, penerima di menara 70 m.
FSPL teoretis pada 2,5 km/433,5 MHz = 93,1 dB; dengan daya ~20 dBm, selisihnya **35,9 dB**.
Angka 35,9 dB itu dipakai sebagai redaman tambahan (antena modul murah, Fresnel, vegetasi).

### 4.3 Hasil model (12 dBm, SF9, BW125, sensitivitas −129,5 dBm)

"Optimal" = RSSI masih ≥ −110 dBm (19,5 dB margin) — angka untuk perencanaan.

| Kondisi | Optimal | Andal (10 dB) | Batas absolut |
|---|---:|---:|---:|
| Luar ruangan, LOS | 1,1 km | 3,3 km | 10 km (horizon) |
| Luar ruangan, terhalang bangunan | 50 m | 104 m | 223 m |
| Luar ruangan, pepohonan | 34 m | 71 m | 152 m |
| Dalam gedung, aula/plaza | 163 m | 386 m | 960 m |
| Dalam gedung, banyak dinding | 34 m | 71 m | 152 m |
| Beda satu lantai | 98 m | 234 m | 581 m |
| Beda dua lantai | 60 m | 141 m | 351 m |

Angka indoor paling lemah dasarnya (kalibrasi berasal dari luar ruangan). Untuk acara, ukur di
lokasi: bawa gate menjauh sambil catat RSSI tiap 5 m sampai melewati −110 dBm (< 15 menit).

---

## 5. Keramaian

| Sumber | Angka |
|---|---|
| Radio SF9, satu kanal, dua arah | ~146 tap/menit (langsung), ~73/menit (lewat relay) |
| Radio SF7 BW125 | 3,2× lebih cepat (~194/menit lewat relay, ~388/menit langsung) |
| Komputasi Pi | ~160 tap/detik (tidak membatasi) |
| Kedatangan 3.000 orang dalam 15 menit | 200 orang/menit — melebihi kapasitas SF9 |
| Kedatangan 3.000 orang dalam 30 menit | 100 orang/menit — mendekati batas |
| Kedatangan 3.000 orang dalam 60 menit | 50 orang/menit |

Pada data yang ada, 50 orang/menit menyisakan ~23 tap di bawah batas 73/menit lewat relay. **Kapasitas jalur fisik belum pernah diuji**, jadi "aman" belum bisa diklaim untuk
angka berapa pun.

Kesimpulan: **kapasitas bergantung pada profil kedatangan, bukan total tiket**, dan batas
di atas masih model airtime murni, bukan hasil uji. Untuk acara
besar dengan gelombang puncak, perlu beberapa gate paralel (masing-masing gateway/kanal
sendiri) atau SF yang lebih cepat.

---

## 6. Kalibrasi Nol Berbasis Modul Berbeda

Satu kasus yang mudah merusak pengukuran: latency dihitung sebagai
`(jam_Pi − timestamp_gate) − offset_boot`. Tetapi `timestamp_gate` berasal dari jam **gate**
(millis sejak boot gate), sedangkan offset dihitung dari jam **gateway**. Dua modul berbeda
tidak pernah boot pada milidetik yang sama, sehingga selisih itu mengukur perbedaan jam boot,
bukan waktu tempuh.

Karena itu panel "latensi" di dashboard **tidak boleh** diklaim sebagai latensi radio. Yang
valid adalah RSSI dan jumlah paket.

---

## 7. Penilaian Klaim

Dari enam klaim "siap konser", yang benar-benar terbukti di perangkat baru satu:

| Klaim | Status | Bukti / batas |
|---|---|---|
| Dashboard live | **Terbukti** | WebSocket `101`, frame snapshot, render tanpa reload |
| Anti-fraud "1 KTP 1 orang" | **Sebagian** | Token habis lalu ditolak; tapi default token_max = 3, dan yang dibatasi hanya UID, bukan orang |
| Failover relay | **Sebagian** | B terbukti batal saat mendengar A; belum diuji skenario A mati total dengan trace servo |
| Aman dari lockdown palsu | **Sebagian** | Anomali tidak auto-lockdown; jalur manual dan TTL belum diuji beban |
| Siap konser | **Belum** | Tidak ada uji pada laju kedatangan puncak |
| Latensi 10 ms (sebagai latensi radio) | **Slideware** | Angka itu waktu proses lokal, bukan NFC->radio->servo |

---

## 8. Batasan dan Risiko Operasi

1. **Satu titik gagal:** Pi, SD card, gateway, dan kabel USB.
2. **Redis tanpa password** secara default.
3. **API tanpa otorisasi aplikasi** (hanya perimeter Tailscale).
4. **LoRa tanpa enkripsi**: UID dikirim sebagai hex; CRC mendeteksi kerusakan, bukan memalsukan pengirim.
5. **Registrasi massal**: impor CSV butuh UID kartu. Kalau belum ada, kartu ditempel satu per satu.
6. **Gate tak bisa dibuka saat jalur balik putus** walaupun keputusan di Pi sudah "boleh".

---

## 9. Rekomendasi

**Gratis, kerjakan dulu:**
1. Uji beban simulasi pada profil kedatangan puncak nyata (pakai `simulate_event.py`).
2. Uji dua arah di venue: langsung, hanya relay A, hanya relay B, dan saat A dimatikan di tengah.
3. Tetapkan ambang go/no-go sebelum uji (mis. p95 tap->servo <= 2 detik, nol debit ganda).

**Baru dibayar kalau gerbang gagal:**
4. Gate paralel atau kanal terpisah bila profil kedatangan melebihi kapasitas.
5. UPS kecil untuk Pi agar SD card tidak korup saat listrik dicabut.
6. Enkripsi/autentikasi LoRa dan auth API bila dipakai di luar perimeter tepercaya.

---

## 10. Lampiran: Metode Pengukuran

| Pengukuran | Metode | Lokasi |
|---|---|---|
| Airtime | Rumus Semtech SX127x, payload 12 byte | laptop |
| Snapshot latency | 20 iterasi `get_snapshot()` di Redis terisolasi | Pi 4 |
| Throughput | PTY -> receiver -> Redis, counter tidak terpangkas | Pi 4 |
| RSSI | `gate:heartbeat:1` dan `gate:log` di Redis | Pi 4 |
| Jangkauan | Link budget + horizon, dikalibrasi RSSI | model |

Semua uji beban dijalankan di **Redis terisolasi (port 6380/6381)**, bukan data acara.
