/*
   relay_node.ino v4 — ESP32 + LoRa (non-blocking + response listening)

   Fungsi:
     1. Dengerin packet dari gate via LoRa (non-blocking)
     2. Cek seen list — sudah pernah di-forward? skip
     3. Kurangi hop_count, hitung ulang CRC
     4. Forward ke LoRa berikutnya (dengan jeda non-blocking)
     5. Setelah forward TAP_REQ, listen RESP dari gateway ~800ms
     6. Auto flush seen list setiap FLUSH_INTERVAL_MS (10 menit)

   Failover:
     Dua relay dipasang di posisi yang sama.
     Keduanya dengerin dan forward secara independen.
     Gateway akan terima dari relay manapun yang sampai duluan.
     Duplikat di-handle oleh gateway dan RPi.

   Fix v4: Non-blocking TX delay + response listening window
           untuk mencegah collision antara relay TX dan gateway RESP.

   Wiring: sama dengan gate_node (LoRa saja, tidak perlu PN532)
*/

#include <SPI.h>
#include <LoRa.h>

#define LORA_SS    5
#define LORA_RST   14
#define LORA_DIO0  2

// ── Konfigurasi — HARUS sama dengan gate_node dan gateway ────
#define LORA_FREQ  433.5E6
#define LORA_SF       9
#define LORA_BW    125E3
#define LORA_CR    5
#define LORA_SW    0x12
#define LORA_POWER    10      // dBm TX; +2 dBi antena = EIRP 12 dBm (maks 12,15)

// ── Konfigurasi — UBAH SESUAI NODE ───────────────────────────
#define RELAY_ID          1               // Ganti: Relay A=1, Relay B=2
// Label yang dicetak di banner. Tanpa ini Relay A dan Gate Node sama-sama
// "Node v4" di serial, dan saat colok-cabut di hub mudah tertukar.
#define RELAY_LABEL       (RELAY_ID == 1 ? "RELAY-A (primer)" : "RELAY-B (standby)")
#define FLUSH_INTERVAL_MS (10 * 60000UL) // 10 menit dalam ms
#define SEEN_LIST_SIZE    50              // max UID di seen list
// Satu paket LoRa 24 hex (SF9/BW125/CR4-5) butuh ~206 ms udara. Jeda antar
// relay HARUS >= satu airtime, kalau tidak dua relay memancar bertumpuk
// (~176 ms tumpang tindih) dan gateway gagal decode keduanya.
#define TX_SLOT_MS        260            // satu slot udara penuh
#define TX_DELAY_MS       (TX_SLOT_MS)    // jeda dasar sebelum forward
// Radio LoRa itu simplex: relay TIDAK bisa mendengar saat ia memancar.
// Karena itu "batalkan kalau mendengar relay lain" tidak pernah bekerja
// saat ramai — ia selalu sibuk TX. Desain yang benar: relay ID 1 adalah
// PRIMER, ID > 1 adalah STANDBY yang hanya memancar kalau primer sudah
// senyap selama PRIMARY_SILENCE_MS. Saat primer sehat kanal terpakai
// sekali; saat primer mati standby mengambil alih setelah jeda itu.
#define FAILOVER_WAIT_MS  (TX_SLOT_MS)
// Standby memakai slot lebih panjang supaya punya jendela dengar sebelum
// memancar. 800 ms > satu airtime (206 ms), jadi ia sempat mendengar
// primer, tapi masih jauh di bawah RESP_TIMEOUT gate (5000 ms).
#define STANDBY_SLOT_MS   800
// Catatan: batas serial 115200 8N1 = 11.520 byte/s (~90 KB per 8 detik).
// Angka itu yang membatasi berapa banyak log yang boleh dicetak per slot.
// Primer dianggap mati kalau senyap selama ini. Harus lebih pendek dari
// jeda antar-paket gate (~4 s pada 15 tap/menit) supaya takeover terdeteksi
// pada paket berikutnya, tapi lebih panjang dari satu ronde relay (~700 ms).
#define PRIMARY_SILENCE_MS 1500
#define RESP_LISTEN_MS    800            // waktu listen RESP setelah forward TAP_REQ

// ── Command codes ────────────────────────────────────────────
#define CMD_TAP_REQ   0x01
#define CMD_RESP_OK   0x02
#define CMD_RESP_DENY 0x03
#define CMD_HEARTBEAT 0x07
#define CMD_EXIT_REQ  0x08  // gate keluar
#define MAX_HOP       3      // harus sama dengan gate_node.ino dan packet.py

// ── Seen list — simpan UID yang sudah di-forward ──────────────
struct SeenEntry {
  uint32_t uid;
  uint32_t ts;
};

SeenEntry seenList[SEEN_LIST_SIZE];
int seenCount = 0;
unsigned long lastFlush = 0;

// ── Non-blocking forward queue (2 slot) ──────────────────────
// Satu slot saja berarti paket yang datang sebelum slot jatuh tempo
// MENIMPA paket lama yang belum terkirim (kehilangan tap tanpa error).
// Dengan dua slot, paket lama selalu terkirim lebih dulu.
#define QUEUE_SLOTS 2
String  pendingPkt[QUEUE_SLOTS];
unsigned long forwardAt[QUEUE_SLOTS];
bool hasPending[QUEUE_SLOTS] = {false, false};
int  qHead = 0;   // slot yang akan dikirim berikutnya
int  qCount = 0;  // jumlah slot terisi
// Penanda & bendera "batal" PER SLOT. Sebelumnya hanya satu pasang untuk
// dua slot: begitu slot baru masuk, slot lama kehilangan penandanya, jadi
// relay cadangan tidak bisa membatalkan paket yang lebih tua.
uint32_t pendingKeyArr[QUEUE_SLOTS]    = {0, 0};      // (gate<<24) ^ uid32
bool     pendingCancelArr[QUEUE_SLOTS] = {false, false};

// Kapan terakhir kali kita mendengar relay PRIMER memancarkan sesuatu.
// Relay standby memakai ini untuk memutuskan apakah primer masih hidup.
unsigned long lastPrimaryHeard = 0;
bool          primaryEverHeard = false;
// Penghitung slot standby yang dibuang, dipakai untuk meredam log.
unsigned long standbyDrops = 0;

// ── Response listening state ─────────────────────────────────
bool respListening = false;
uint32_t listenUid = 0;
uint8_t  listenGate = 0;
unsigned long listenStart = 0;

// ── CRC-16 — sama persis dengan gate_node ────────────────────
uint16_t crc16(uint8_t *data, uint8_t len) {
  uint16_t crc = 0xFFFF;
  for (uint8_t i = 0; i < len; i++) {
    crc ^= (uint16_t)data[i] << 8;
    for (uint8_t j = 0; j < 8; j++)
      crc = (crc & 0x8000) ? (crc << 1) ^ 0x1021 : crc << 1;
  }
  return crc;
}

// ── Helper: hex string -> bytes ───────────────────────────────
bool hexToBytes(String hex, uint8_t *out, uint8_t len) {
  if (hex.length() != len * 2) return false;
  for (uint8_t i = 0; i < len; i++) {
    String byteStr = hex.substring(i*2, i*2+2);
    for (int j = 0; j < 2; j++) {
      char c = byteStr[j];
      if (!((c>='0'&&c<='9')||(c>='A'&&c<='F')||(c>='a'&&c<='f')))
        return false;
    }
    out[i] = (uint8_t)strtol(byteStr.c_str(), NULL, 16);
  }
  return true;
}

// ── Seen list management ──────────────────────────────────────
uint32_t uidToUint32(uint8_t *uid) {
  return ((uint32_t)uid[0] << 24) | ((uint32_t)uid[1] << 16) |
         ((uint32_t)uid[2] << 8)  |  (uint32_t)uid[3];
}

// TTL pendek: cukup menutup retry gate (0/5/10 s), bukan 10 menit.
// Tanpa TTL, peserta dengan token lebih dari satu tidak bisa masuk lagi.
#define SEEN_TTL_MS 2000UL               // > waktu salinan relay (<1,1 dtk), < retry gate (5 dtk): retry TIDAK boleh dibuang seen-list

bool isInSeenList(uint32_t uid) {
  unsigned long now = millis();
  for (int i = 0; i < seenCount; i++) {
    if (seenList[i].uid == uid && (now - seenList[i].ts < SEEN_TTL_MS)) return true;
    // Entri kedaluwarsa dengan key sama TIDAK boleh menghentikan pencarian:
    // duplikat basi di depan tidak boleh menutupi entri segar di belakangnya.
  }
  return false;
}

void addToSeenList(uint32_t uid) {
  // Refresh entri lama dengan key sama alih-alih menambah duplikat —
  // duplikat basi adalah penyebab isInSeenList generasi sebelumnya gagal.
  for (int i = 0; i < seenCount; i++) {
    if (seenList[i].uid == uid) { seenList[i].ts = (uint32_t)millis(); return; }
  }
  if (seenCount < SEEN_LIST_SIZE) {
    seenList[seenCount++] = {uid, (uint32_t)millis()};
  } else {
    for (int i = 0; i < SEEN_LIST_SIZE - 1; i++)
      seenList[i] = seenList[i+1];
    seenList[SEEN_LIST_SIZE-1] = {uid, (uint32_t)millis()};
  }
}

void flushSeenList() {
  Serial.printf("[FLUSH] Seen list dikosongkan (%d entries)\n", seenCount);
  seenCount = 0;
  memset(seenList, 0, sizeof(seenList));
  lastFlush = millis();
}

// ── Build packet dengan hop_count dikurangi 1 ────────────────
String decrementHopAndRebuild(uint8_t *pkt) {
  pkt[6] = pkt[6] - 1;
  uint16_t crc = crc16(pkt, 10);
  pkt[10] = (crc >> 8) & 0xFF;
  pkt[11] =  crc & 0xFF;

  String hex = "";
  for (uint8_t i = 0; i < 12; i++) {
    if (pkt[i] < 0x10) hex += "0";
    hex += String(pkt[i], HEX);
  }
  hex.toUpperCase();
  return hex;
}

// ── Transmit hex via LoRa lalu kembali ke RX ─────────────────
void txLoRa(String hex) {
  LoRa.beginPacket();
  LoRa.print(hex);
  LoRa.endPacket();
  LoRa.receive();
}

// ── Flush pending forward jika sudah waktunya ────────────────
void flushPending() {
  if (qCount == 0) return;
  int s = qHead;

  if (pendingCancelArr[s]) {
    Serial.printf("[FAILOVER] Relay lain sudah forward — batal pancar slot %d (relay %d)\n", s, RELAY_ID);
    pendingCancelArr[s] = false;
    pendingKeyArr[s]    = 0;
    hasPending[s] = false;
    pendingPkt[s] = "";
    qHead = (qHead + 1) % QUEUE_SLOTS; qCount--;
    return;
  }

  // ── Gerbang standby (keputusan di sini, bukan saat terima) ──
  // Kalau primer terdengar dalam PRIMARY_SILENCE_MS terakhir, paket ini
  // sudah diurus primer — slot kita dibuang TANPA memancar. Kalau primer
  // mati (senyap > PRIMARY_SILENCE_MS), kita ambil alih.
  if (RELAY_ID > 1 && primaryEverHeard &&
      (millis() - lastPrimaryHeard < PRIMARY_SILENCE_MS)) {
    // Dicetak sekali tiap 50 slot yang dibuang. Serial.begin(115200) 8N1
    // hanya sanggup 11.520 byte/s, jadi mencetak tiap slot membuat keluaran
    // jenuh dan Serial.print memblokir loop sampai buffer UART kosong.
    if (++standbyDrops % 50 == 1) {
      Serial.printf("[STANDBY] Primer aktif %lums lalu — %lu slot dibuang (relay %d)\n",
                    millis() - lastPrimaryHeard, standbyDrops, RELAY_ID);
    }
    hasPending[s]    = false;
    pendingPkt[s]    = "";
    pendingKeyArr[s] = 0;
    qHead = (qHead + 1) % QUEUE_SLOTS; qCount--;
    return;
  }

  if (millis() < forwardAt[s]) return;

  txLoRa(pendingPkt[s]);

  Serial.printf("[FWD] %s\n", pendingPkt[s].c_str());

  // Ikat konteks listen ke packet yang BARU SAJA dipancarkan dari slot
  // ini (bukan frame terakhir yang di-enqueue): parse packet keluarnya.
  {
    uint8_t out[12];
    if (pendingPkt[s].length() == 24 && hexToBytes(pendingPkt[s], out, 12) &&
        (out[0] == CMD_TAP_REQ || out[0] == CMD_EXIT_REQ)) {
      if (respListening) {
        Serial.println("[LISTEN-CANCEL] Listen sebelumnya dibatalkan");
        respListening = false;
      }
      listenGate = out[1];
      listenUid  = ((uint32_t)out[2] << 24) | ((uint32_t)out[3] << 16) |
                   ((uint32_t)out[4] << 8) | out[5];
      respListening = true;
      listenStart   = millis();
      Serial.printf("[LISTEN] Menunggu RESP dari gateway (UID:%08X Gate:%d) max %dms\n",
                    listenUid, listenGate, RESP_LISTEN_MS);
    }
  }

  hasPending[s] = false;
  pendingPkt[s] = "";
  qHead = (qHead + 1) % QUEUE_SLOTS; qCount--;
}

// ── Handle satu LoRa packet masuk ────────────────────────────
void handlePacket() {
  int packetSize = LoRa.parsePacket();
  if (packetSize == 0) return;

  String payload = "";
  while (LoRa.available())
    payload += (char)LoRa.read();
  payload.trim();
  payload.toUpperCase();

  int rssi = LoRa.packetRssi();
  Serial.printf("[RXPKT] len:%d rssi:%d %s\n", payload.length(), rssi, payload.c_str());

  // Validasi format: harus tepat 24 char hex
  if (payload.length() != 24) {
    Serial.printf("[SKIP] Bukan 24 char: '%s'\n", payload.c_str());
    return;
  }

  uint8_t pkt[12];
  if (!hexToBytes(payload, pkt, 12)) {
    Serial.printf("[SKIP] Non-hex: '%s'\n", payload.c_str());
    return;
  }

  uint16_t crcRecv = ((uint16_t)pkt[10] << 8) | pkt[11];
  uint16_t crcCalc = crc16(pkt, 10);
  if (crcRecv != crcCalc) {
    Serial.printf("[SKIP] CRC mismatch — recv:0x%04X calc:0x%04X\n",
                  crcRecv, crcCalc);
    return;
  }

  uint8_t hopCount = pkt[6];
  uint8_t gateId   = pkt[1];
  uint32_t uid32   = uidToUint32(&pkt[2]);
  uint8_t cmd      = pkt[0];

  // Paket yang kita dengar dengan hop LEBIH RENDAH dari MAX_HOP berarti
  // sudah pernah dilewatkan relay lain — itu bukti relay primer masih hidup.
  // Dipakai relay standby untuk memutuskan perlu mengambil alih atau tidak.
  if (hopCount < MAX_HOP) {
    lastPrimaryHeard = millis();
    primaryEverHeard = true;
  }

  // ── RESPONSE LISTENING MODE ──────────────────────────────
  // Jika sedang menunggu RESP dari gateway untuk UID+gate tertentu,
  // forward segera tanpa queue/delay
  if (respListening && (cmd == CMD_RESP_OK || cmd == CMD_RESP_DENY)) {
    if (uid32 == listenUid && gateId == listenGate) {
      if (hopCount == 0) {
        Serial.printf("[LISTEN-SKIP] RESP hop=0, tidak di-relay\n");
        respListening = false;
        return;
      }
      String forwardPkt = decrementHopAndRebuild(pkt);
      txLoRa(forwardPkt);
      respListening = false;
      Serial.printf("[FWD-RESP] Gate:%d UID:%08X cmd:0x%02X hop:%d->%d rssi:%d dBm\n",
                    gateId, uid32, cmd, hopCount, hopCount-1, rssi);
      Serial.printf("           %s -> %s\n", payload.c_str(), forwardPkt.c_str());
      return;
    }
    // RESP untuk UID/gate lain — proses seperti biasa (queue forward)
  }

  // ── Deteksi relay lain sudah meneruskan paket ini ────────
  // Kalau kita mendengar salinan paket ini (hop sudah berkurang), relay
  // primer jelas masih hidup dan sudah mengerjakannya — slot kita dibuang.
  // Ini tetap berguna saat sepi; mekanisme UTAMA untuk kondisi ramai
  // adalah gerbang PRIMARY_SILENCE_MS di bawah.
  if (RELAY_ID > 1 && hopCount < MAX_HOP) {
    uint32_t key = ((uint32_t)gateId << 24) ^ uid32;
    for (int i = 0; i < QUEUE_SLOTS; i++) {
      if (hasPending[i] && pendingKeyArr[i] == key && !pendingCancelArr[i]) {
        pendingCancelArr[i] = true;
        Serial.printf("[FAILOVER] Dengar relay lain forward gate:%d UID:%08X — batal slot %d\n",
                      gateId, uid32, i);
      }
    }
  }

  // ── Hop count check ──────────────────────────────────────
  // hop 0 = sudah sampai tujuan. hop > MAX_HOP = rusak/iseng, dan kalau
  // diteruskan dua relay bisa saling lempar sampai hop habis (±255 TX).
  if (hopCount == 0 || hopCount > MAX_HOP) {
    Serial.printf("[SKIP] Hop=%d di luar 1..%d, tidak di-relay\n", hopCount, MAX_HOP);
    return;
  }

  // ── Seen list ────────────────────────────────────────────
  // TAP_REQUEST dan HEARTBEAT dua-duanya didedup. Tanpa ini satu heartbeat
  // hop 3 diteruskan berantai oleh tiap relay dan memicu TX sia-sia.
  uint32_t seenKey = uid32 ^ ((uint32_t)gateId << 24);
  bool seenHit = (cmd == CMD_TAP_REQ || cmd == CMD_HEARTBEAT || cmd == CMD_EXIT_REQ) && isInSeenList(seenKey);
  if (cmd == CMD_TAP_REQ) {
    Serial.printf("[SEEN] key:%08X count:%d hit:%d hop:%d\n", seenKey, seenCount, seenHit ? 1 : 0, hopCount);
  }
  if (seenHit) {
    Serial.printf("[SKIP] gate:%d UID:%08X cmd:0x%02X sudah di-forward\n",
                  gateId, uid32, cmd);
    return;
  }

  // ── Queue forward (non-blocking) ─────────────────────────
  if (cmd == CMD_TAP_REQ || cmd == CMD_HEARTBEAT || cmd == CMD_EXIT_REQ) addToSeenList(seenKey);
  String forwardPkt = decrementHopAndRebuild(pkt);

  // Keputusan standby TIDAK di sini. Saat paket baru diterima, primer belum
  // sempat memancarkan salinannya, jadi "primer senyap" akan selalu benar
  // dan standby selalu ikut memancar (sudah terbukti di uji laju realistis:
  // 11 dari 11 paket ikut dipancarkan). Keputusan dipindah ke flushPending,
  // yaitu saat slot kita benar-benar tiba — di situ kita sudah punya
  // kesempatan mendengar primer.
  //
  // Standby tetap memakai jeda lebih panjang (STANDBY_SLOT_MS) supaya ada
  // jendela dengar sebelum ia memancar. Primer tetap di slot 260 ms.
  unsigned long delayMs = (RELAY_ID == 1)
    ? TX_SLOT_MS + random(0, 10)
    : STANDBY_SLOT_MS + random(0, 10);

  // Antre di slot bebas. Kalau antrean penuh, paket TERTUA DIBUANG tanpa
  // memancar: memancar seketika melanggar disiplin slot dan bisa menabrak
  // slot relay lain. Lebih baik kehilangan satu paket daripada merusak
  // anti-tabrakan (gate akan retry untuk tap).
  if (qCount == QUEUE_SLOTS) {
    int oldest = qHead;
    Serial.printf("[FWD-PENUH] antrean penuh — buang tertua: %s\n", pendingPkt[oldest].c_str());
    hasPending[oldest]       = false;
    pendingCancelArr[oldest] = false;
    pendingKeyArr[oldest]    = 0;
    pendingPkt[oldest]       = "";
    qHead = (qHead + 1) % QUEUE_SLOTS;
    qCount--;
  }
  // Jadwal minimal setelah slot terakhir yang masih antre.
  if (qCount > 0) {
    int lastSlot = (qHead + qCount - 1) % QUEUE_SLOTS;
    if (millis() + delayMs < forwardAt[lastSlot])
      delayMs = forwardAt[lastSlot] - millis() + TX_SLOT_MS;
  }
  int slot = (qHead + qCount) % QUEUE_SLOTS;
  pendingPkt[slot]       = forwardPkt;
  forwardAt[slot]        = millis() + delayMs;
  hasPending[slot]       = true;
  pendingCancelArr[slot] = false;
  pendingKeyArr[slot]    = ((uint32_t)gateId << 24) ^ uid32;
  qCount++;

  // Konteks listen TIDAK diikat di sini. Mengikatnya saat enqueue membuat
  // frame lain yang masuk sesudahnya (mis. RESP balasan yang tiba sebelum
  // slot TAP ini flush) menimpa listenGate/listenUid, sehingga listen tidak
  // pernah mulai. Pengikatan dilakukan di flushPending, dari packet yang
  // benar-benar dipancarkan dari slot.

  Serial.printf("[QUEUE] Gate:%d UID:%08X cmd:0x%02X hop:%d delay:%lums rssi:%d dBm\n",
                gateId, uid32, cmd, hopCount, delayMs, rssi);
  Serial.printf("        %s -> %s\n", payload.c_str(), forwardPkt.c_str());
}


void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.printf("\n=== Relay Node v4 (ID: %d) :: %s ===\n", RELAY_ID, RELAY_LABEL);
  Serial.printf("Flush: 10min | TX delay: %dms | Resp listen: %dms\n\n",
                TX_DELAY_MS, RESP_LISTEN_MS);

  LoRa.setPins(LORA_SS, LORA_RST, LORA_DIO0);
  if (!LoRa.begin(LORA_FREQ)) { Serial.println("[ERROR] LoRa!"); while(1); }
  LoRa.setSpreadingFactor(LORA_SF);
  LoRa.setSignalBandwidth(LORA_BW);
  LoRa.setCodingRate4(LORA_CR);
  LoRa.setSyncWord(LORA_SW);
  LoRa.setTxPower(LORA_POWER);

  Serial.printf("[OK] LoRa %.1f MHz SF%d BW%dk pwr%ddBm SW:0x%02X\n",
                LORA_FREQ/1e6, LORA_SF, (int)(LORA_BW/1000), LORA_POWER, LORA_SW);
  Serial.println("[OK] Menunggu packet dari gate...\n");

  lastFlush = millis();
}


void loop() {
  // ── Auto flush seen list setiap 10 menit ────────────────
  if (millis() - lastFlush >= FLUSH_INTERVAL_MS) {
    flushSeenList();
  }


  // ── Timeout response listening ──────────────────────────
  if (respListening && (millis() - listenStart >= RESP_LISTEN_MS)) {
    respListening = false;
    Serial.printf("[LISTEN-TIMEOUT] Tidak ada RESP dari gateway (UID:%08X Gate:%d)\n",
                  listenUid, listenGate);
  }

  // ── Cek packet masuk DULU ───────────────────────────────
  // handlePacket memperbarui lastPrimaryHeard dan membatalkan slot
  // standby (FAILOVER) dari salinan yang baru masuk. Keputusan standby
  // di flushPending harus memakai state itu — kalau flush jalan duluan
  // (urutan lama), ia memutuskan dengan state basi dan ikut memancar.
  handlePacket();

  // ── Flush pending forward (non-blocking) ────────────────
  flushPending();
}
