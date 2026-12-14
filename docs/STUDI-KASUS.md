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

### 4.1 Metode

Link budget: daya pancar 17 dBm + antena 2 dBi (tx) + 2 dBi (rx) − sensitivitas SX1278.
Model path loss log-distance dengan eksponen lingkungan *n* yang berbeda per kondisi.
LOS dibatasi horizon radio, bukan hasil rumus yang tak terbatas.

### 4.2 Hasil (SF9 BW125, dipakai sekarang)

| Kondisi | Jangkauan model |
|---|---:|
| Luar ruang, line-of-sight | ~6,2 km (batas horizon antena 1,5 m) |
| Luar ruang, kerumunan/pohon (n=2,6) | ~2 km |
| Dalam gedung, hall/koridor (n=2,8) | ~1,1 km |
| Dalam gedung, banyak dinding (n=3,3) | ~180 m |
| Terhalang bangunan/metal (n=3,7) | ~60 m |

### 4.3 Kalibrasi dengan RSSI terukur

RSSI nyata yang tercatat di perangkat (gate -> gateway lewat relay, dalam ruangan):
**−81 sampai −89 dBm**. Dari angka itu, path loss ≈ 106 dB, yang setara dengan:

| Asumsi lingkungan | Jarak perkiraan |
|---|---:|
| n = 2,0 (ruang terbuka) | ~11 km (tidak realistis, ada pantulan) |
| n = 2,8 (indoor) | ~770 m |
| n = 3,3 (banyak dinding) | ~280 m |

Penting: nilai RSSI itu **bukan jarak fisik**. Antena yang berdekatan dengan orientasi buruk
bisa memberi −85 dBm. Untuk jarak nyata, harus diukur dengan uji lapangan.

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
