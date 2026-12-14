/*
  gate_node.ino v4 — ESP32 + LoRa + PN532 + Servo SG90

  Alur:
    1. Tap KTP → kirim TAP_REQUEST via LoRa
    2. Tunggu RESP_OK atau RESP_DENY dari RPi (via Gateway)
    3. RESP_OK  → servo buka 3 detik lalu tutup otomatis
    4. RESP_DENY → LED merah sebentar, gate tetap tutup

  Wiring Servo SG90:
    Merah  → 5V (VIN ESP32, BUKAN 3.3V)
    Coklat → GND
    Kuning → GPIO 13

  Wiring LoRa & PN532 sama seperti sebelumnya.
*/

#include <SPI.h>
#include <LoRa.h>
#include <Wire.h>
#include <Adafruit_PN532.h>
#include <ESP32Servo.h>   // Library Manager: cari "ESP32Servo"

// ── Pin LoRa ──────────────────────────────────────────────────
#define LORA_SS    5
#define LORA_RST   14
#define LORA_DIO0  2

// ── Pin PN532 I2C ─────────────────────────────────────────────
#define SDA_PIN 21
#define SCL_PIN 22
// IRQ/RST tidak disambung di wiring gate (hanya SDA/SCL/VCC/GND).
// Konstruktor Adafruit_PN532(irq, reset) WAJIB diisi nomor pin; jangan
// pernah isi dengan SDA/SCL — begin() men-toggle pin reset sebagai GPIO
// dan itu mematikan bus I2C (gejala: "PN532 gagal" terus-menerus).
#define PN532_IRQ 27
#define PN532_RST 32

// ── Pin Servo & LED ───────────────────────────────────────────
#define SERVO_PIN     13
#define SERVO_OPEN    90    // derajat posisi buka
#define SERVO_CLOSE   0     // derajat posisi tutup
#define SERVO_OPEN_MS 3000  // buka 3 detik
#define LED_GREEN     25
#define LED_RED       26

// ── Konfigurasi ───────────────────────────────────────────────
#define GATE_ID       1
// Peran gerbang: 0 = masuk (potong kuota), 1 = keluar (catat saja).
// Gate 1 diset masuk, gate 2 diset keluar untuk acara ini.
#define GATE_IS_EXIT  0
#define LORA_FREQ     433.5E6
#define LORA_SF       9
#define LORA_BW       125E3
#define LORA_CR       5
#define LORA_SW       0x12
#define LORA_POWER    10      // dBm TX; +2 dBi antena = EIRP 12 dBm (maks 12,15)
#define MAX_HOP       3
#define RESP_TIMEOUT  5000  // max tunggu response: 5 detik
#define MAX_RETRY     2     // maks retry kalau timeout

// ── Command codes ─────────────────────────────────────────────
#define CMD_TAP_REQ   0x01
#define CMD_RESP_OK   0x02
#define CMD_RESP_DENY 0x03
#define CMD_LOCKDOWN  0x05  // RPi: kunci gate
#define CMD_UNLOCK    0x06  // RPi: buka kunci
#define CMD_HEARTBEAT 0x07  // Gate -> RPi: heartbeat
#define CMD_EXIT_REQ  0x08  // Gate -> RPi: kartu keluar

#define HEARTBEAT_INTERVAL 30000  // 30 detik
// Samakan dengan TAILGATING_WINDOW_SEC di anomaly.py:28 (30 detik).
// Tap UID yang sama sebelum jendela ini habis = tailgating di server.
#define RETAP_COOLDOWN_MS 30000

Adafruit_PN532 nfc(PN532_IRQ, PN532_RST);
Servo gateServo;

bool waitingResponse = false;
bool isLocked         = false;  // true = gate sedang lockdown
unsigned long tapSentAt = 0;
unsigned long lastHeartbeat = 0;
int  retryCount  = 0;
String lastPacket = "";

// ── Debounce kartu ────────────────────────────────────────────
// Satu penempatan kartu = satu tap. Kartu dianggap dicabut hanya setelah
// beberapa kali gagal baca berturut-turut. Tap kedua < 30 detik memicu
// TAILGATING (anomaly.py:28) yang berujung lockdown gate.
#define MISS_RESET      3      // 3 kali gagal baca berturut = kartu dicabut
// Polling NFC sengaja cepat: kalau timeout-nya 500ms, tap-angkat cepat
// tidak pernah terdeteksi sebagai "kartu diangkat" (butuh 4x500ms).
#define NFC_READ_TIMEOUT_MS 150

uint8_t       pendingUid[4] = {0};   // UID yang sedang menunggu RESP
uint8_t       lastUid[4]    = {0};
bool          cardPresent   = false; // kartu terakhir masih menempel?
unsigned long lastUidMs     = 0;
uint8_t       missCount     = 0;
bool          nfc_ready     = true;   // hasil probe kesehatan terakhir
unsigned long lastNfcHealthMs = 0;    // waktu probe kesehatan terakhir
#define NFC_HEALTH_PERIOD_MS 10000    // probe firmware tiap 10 detik
#define NFC_ABSENT_DELAY_MS 200       // jeda saat reader absen (cegah loop rapat)

// Lockdown lokal berkedaluwarsa: server mengirim TTL, tapi jalur balik LoRa
// lossy. Kalau UNLOCK hilang, gate tidak boleh tertutup selamanya.
#define LOCKDOWN_TTL_MS 300000UL      // 5 menit, sama dengan AUTO_LOCKDOWN_SEC
unsigned long lockdownUntil = 0;

// UID tap terakhir yang benar-benar dikirim — penjaga tailgating 30 detik
uint8_t       lastTapUid[4] = {0};
bool          haveLastTap   = false;
unsigned long lastTapMs     = 0;
unsigned long lastHeldLog   = 0;

// ── Servo non-blocking ────────────────────────────────────────
bool          servoOpen     = false;
unsigned long servoOpenedAt = 0;


uint16_t crc16(uint8_t *data, uint8_t len) {
  uint16_t crc = 0xFFFF;
  for (uint8_t i = 0; i < len; i++) {
    crc ^= (uint16_t)data[i] << 8;
    for (uint8_t j = 0; j < 8; j++)
      crc = (crc & 0x8000) ? (crc << 1) ^ 0x1021 : crc << 1;
  }
  return crc;
}


String buildHeartbeatPacket() {
  // Format: CMD + GATE_ID + GATE_ID + isLocked + 00 + 0000 + CRC
  uint8_t pkt[12] = {0};
  pkt[0] = CMD_HEARTBEAT;
  pkt[1] = GATE_ID;
  // Byte 2 ikut GATE_ID supaya gateway yang dedup per uid32 tidak
  // menganggap heartbeat dua gate berbeda sebagai duplikat.
  pkt[2] = GATE_ID;
  if (isLocked && lockdownUntil && millis() > lockdownUntil) {
    isLocked = false;   // TTL habis → buka sendiri
    Serial.println("[TTL] Lockdown kedaluwarsa lokal");
  }
  pkt[3] = isLocked ? 0x01 : 0x00;  // status gate
  pkt[4] = nfc_ready ? 0x00 : 0x01; // status reader: 1 = PN532 bisu
  // byte 4-5 padding 0x00
  // Hop diisi MAX_HOP: dengan 0, relay membuangnya (relay_node.ino:231)
  // sehingga gateway tidak pernah menerima heartbeat kalau lewat relay.
  pkt[6] = MAX_HOP;
  pkt[7] = 0x00;
  uint16_t ts = (millis() / 1000) % 65535;
  pkt[8]  = (ts >> 8) & 0xFF;
  pkt[9]  =  ts & 0xFF;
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

String buildTapPacket(uint8_t *uid, uint8_t uidLen) {
  uint8_t pkt[12] = {0};
  pkt[0] = GATE_IS_EXIT ? CMD_EXIT_REQ : CMD_TAP_REQ;
  pkt[1] = GATE_ID;
  for (uint8_t i = 0; i < 4; i++)
    pkt[2+i] = (i < uidLen) ? uid[i] : 0x00;
  pkt[6] = MAX_HOP;
  pkt[7] = 0x00;
  uint16_t ts = (millis() / 1000) % 65535;
  pkt[8]  = (ts >> 8) & 0xFF;
  pkt[9]  =  ts & 0xFF;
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


void openGate() {
  Serial.println("[SERVO] Buka — 3 detik");
  gateServo.write(SERVO_OPEN);
  digitalWrite(LED_GREEN, HIGH);
  digitalWrite(LED_RED,   LOW);
  servoOpen     = true;
  servoOpenedAt = millis();
}

// Dipanggil setiap loop: menutup servo saat waktunya, tanpa memblokir
// penerimaan LoRa (LOCKDOWN/UNLOCK tetap bisa masuk saat gate terbuka).
void serviceServo() {
  if (!servoOpen) return;
  if (millis() - servoOpenedAt < SERVO_OPEN_MS) return;
  gateServo.write(SERVO_CLOSE);
  digitalWrite(LED_GREEN, LOW);
  servoOpen = false;
  Serial.println("[SERVO] Tutup");
}

void lockdownFeedback() {
  // LED merah nyala terus saat lockdown
  digitalWrite(LED_RED, HIGH);
  gateServo.write(SERVO_CLOSE);
  Serial.println("[LOCK] Gate dalam mode LOCKDOWN");
}

void unlockFeedback() {
  digitalWrite(LED_RED, LOW);
  Serial.println("[LOCK] Gate dibuka kembali");
}

void denyGate() {
  Serial.println("[DENY] Akses ditolak");
  for (int i = 0; i < 3; i++) {
    digitalWrite(LED_RED, HIGH); delay(200);
    digitalWrite(LED_RED, LOW);  delay(200);
  }
}

// Kartu yang sama tap ulang sebelum cooldown — seperti gate transit:
// "sudah tap", bukan ditolak. Cukup kedip merah dua kali.
void alreadyTappedFeedback() {
  for (int i = 0; i < 2; i++) {
    digitalWrite(LED_RED, HIGH); delay(120);
    digitalWrite(LED_RED, LOW);  delay(120);
  }
}


void checkLoRaResponse() {
  int packetSize = LoRa.parsePacket();
  if (packetSize == 0) return;

  String payload = "";
  while (LoRa.available())
    payload += (char)LoRa.read();
  payload.trim();
  payload.toUpperCase();

  if (payload.length() != 24) return;

  uint8_t pkt[12];
  for (int i = 0; i < 12; i++)
    pkt[i] = (uint8_t)strtol(payload.substring(i*2, i*2+2).c_str(), NULL, 16);

  uint16_t crcRecv = ((uint16_t)pkt[10] << 8) | pkt[11];
  if (crc16(pkt, 10) != crcRecv) { Serial.println("[RX] CRC err"); return; }

  uint8_t cmd    = pkt[0];
  uint8_t gateId = pkt[1];

  // Abaikan packet yang bukan untuk gate ini
  if (gateId != GATE_ID) return;

  // Hanya RESP untuk UID yang sedang ditunggu yang dianggap sah.
  // Tanpa ini, RESP telat milik UID lain bisa membuka gate untuk orang lain.
  bool uidMatch = (memcmp(pkt + 2, pendingUid, 4) == 0);

  if (cmd == CMD_LOCKDOWN) {
    Serial.printf("[RX] LOCKDOWN gate=%d\n", gateId);
    isLocked = true;
    lockdownUntil = millis() + LOCKDOWN_TTL_MS;
    lockdownFeedback();
    return;
  }
  if (cmd == CMD_UNLOCK) {
    Serial.printf("[RX] UNLOCK gate=%d\n", gateId);
    isLocked = false;
    lockdownUntil = 0;
    unlockFeedback();
    return;
  }

  if (cmd == CMD_RESP_OK || cmd == CMD_RESP_DENY) {
    if (!waitingResponse) return;             // tidak ada tap yang menunggu
    if (!uidMatch) {
      Serial.printf("[RX] RESP UID lain (%02X%02X%02X%02X) — diabaikan\n",
                    pkt[2], pkt[3], pkt[4], pkt[5]);
      return;
    }

    unsigned long latency = millis() - tapSentAt;
    Serial.printf("[RX] cmd=0x%02X gate=%d latency=%lums\n", cmd, gateId, latency);

    waitingResponse = false;
    lastPacket      = "";
    retryCount      = 0;
    // RESP_OK bisa tiba setelah LOCKDOWN dikirim (paket sudah di jalan).
    // Jangan pernah membuka palang saat gate terkunci.
    if (cmd == CMD_RESP_OK && !isLocked) openGate();
    else                                denyGate();
  }
}


void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.printf("\n=== Gate Node v4 (GATE_ID %d, %s) ===\n",
                GATE_ID, GATE_IS_EXIT ? "GERBANG KELUAR" : "GERBANG MASUK");

  pinMode(LED_GREEN, OUTPUT);
  pinMode(LED_RED,   OUTPUT);

  gateServo.attach(SERVO_PIN);
  gateServo.write(SERVO_CLOSE);
  delay(300);
  Serial.println("[OK] Servo ready");

  LoRa.setPins(LORA_SS, LORA_RST, LORA_DIO0);
  for (uint8_t attempt = 1; !LoRa.begin(LORA_FREQ); attempt++) {
    Serial.printf("[ERROR] LoRa gagal (percobaan %d/10)\n", attempt);
    delay(1000);
    if (attempt >= 10) { Serial.println("[FATAL] LoRa — restart"); ESP.restart(); }
  }
  LoRa.setSpreadingFactor(LORA_SF);
  LoRa.setSignalBandwidth(LORA_BW);
  LoRa.setCodingRate4(LORA_CR);
  LoRa.setSyncWord(LORA_SW);
  LoRa.setTxPower(LORA_POWER);
  LoRa.receive();
  Serial.printf("[OK] LoRa %.1f MHz SF%d BW%dk pwr%ddBm\n",
                LORA_FREQ/1e6, LORA_SF, (int)(LORA_BW/1000), LORA_POWER);

  Wire.begin(SDA_PIN, SCL_PIN);   // eksplisit: jangan bergantung default pin
  nfc.begin();
  // PN532 butuh sekitar 5 detik setelah power-on sebelum menjawab I2C.
  // Jendela pemanasan harus lebih panjang dari itu, kalau tidak gate akan
  // menyerah persis sebelum chip-nya siap (pernah terjadi: 10 x 500 ms).
  bool nfcBootOk = false;
  for (uint8_t attempt = 1; attempt <= 15; attempt++) {
    if (nfc.getFirmwareVersion()) { nfcBootOk = true; break; }
    Serial.printf("[ERROR] PN532 gagal (percobaan %d/15) — cek DIP SW1=ON SW2=OFF\n", attempt);
    delay(1000);
    nfc.begin();
  }
  if (nfcBootOk) {
    nfc.SAMConfig();
    nfc_ready = true;
  } else {
    // Jangan restart. Gate tetap mengirim heartbeat dengan penanda reader
    // mati, sehingga dashboard menampilkan fault alih-alih gate yang hilang
    // sama sekali. Pemulihan berkala di loop() akan terus mencoba.
    nfc_ready = false;
    Serial.println("[WARN] PN532 tidak ada — gate jalan tanpa reader");
  }
  lastHeartbeat  = millis();
  // Inisialisasi di sini, bukan 0. Dengan 0, syarat
  // (millis() - lastNfcHealthMs >= NFC_HEALTH_PERIOD_MS) benar terus selama
  // NFC_HEALTH_PERIOD_MS pertama, sehingga probe PN532 berjalan setiap
  // iterasi loop() — ribuan kali per detik, dan membanjiri serial.
  lastNfcHealthMs = millis();
  Serial.printf("[OK] Gate %d siap — tempelkan kartu...\n\n", GATE_ID);
}


void loop() {
  // Servo ditutup di sini, bukan dengan delay() — supaya LoRa tetap dibaca
  serviceServo();

  // ── Probe kesehatan reader (terpisah dari deteksi kartu) ──
  // getFirmwareVersion() hanya lewat I2C, jadi ini benar-benar menandakan
  // reader hidup atau mati. Deteksi kartu TIDAK dipakai untuk menilai
  // kesehatan: readPassiveTargetID() mengembalikan false juga saat medan RF
  // kosong (tidak ada kartu), sehingga reader sehat pun akan tampak "bisu".
  if (millis() - lastNfcHealthMs >= NFC_HEALTH_PERIOD_MS) {
    lastNfcHealthMs = millis();
    bool alive = nfc.getFirmwareVersion();
    if (!alive) {
      // Dicetak sekali tiap NFC_HEALTH_PERIOD_MS, bukan tiap loop. Sebelum
      // ini lastNfcHealthMs=0 membuat syarat di atas benar terus selama
      // 10 detik pertama, sehingga probe (dan log-nya) berjalan ribuan kali
      // per detik.
      Serial.println("[RECOVER] PN532 tidak menjawab probe — re-init");
      Wire.begin(SDA_PIN, SCL_PIN);
      nfc.begin();
      alive = nfc.getFirmwareVersion();
      if (alive) {
        nfc.SAMConfig();
        Serial.println("[RECOVER] PN532 pulih setelah re-init");
      } else {
        Serial.println("[ERROR] PN532 tetap tidak menjawab");
      }
    } else if (!nfc_ready) {
      nfc.SAMConfig();
      Serial.println("[RECOVER] PN532 pulih");
    }
    nfc_ready = alive;
  }

  // ── Heartbeat tiap 30 detik ──────────────────────────────
  if (millis() - lastHeartbeat >= HEARTBEAT_INTERVAL) {
    String hb = buildHeartbeatPacket();
    Serial.printf("[HB] %s\n", hb.c_str());
    LoRa.beginPacket();
    LoRa.print(hb);
    LoRa.endPacket();
    LoRa.receive();
    lastHeartbeat = millis();
  }

  // Timeout: retry atau deny kalau habis percobaan
  if (waitingResponse && (millis() - tapSentAt > RESP_TIMEOUT)) {
    if (retryCount < MAX_RETRY && lastPacket.length() == 24) {
      retryCount++;
      unsigned long backoff = random(100, 301) + (random(0, 200) * retryCount);
      Serial.printf("[RETRY %d/%d] Backoff %lums\n", retryCount, MAX_RETRY, backoff);
      delay(backoff);
      Serial.printf("[RETX] %s\n", lastPacket.c_str());
      LoRa.beginPacket();
      LoRa.print(lastPacket);
      LoRa.endPacket();
      LoRa.receive();
      tapSentAt = millis();
      Serial.println("[WAIT] Retry — menunggu response...");
    } else {
      Serial.println("[TIMEOUT] Tidak ada response");
      waitingResponse = false;
      lastPacket = "";
      retryCount = 0;
      denyGate();
    }
  }

  // Selagi nunggu response, cek LoRa terus
  if (waitingResponse) {
    checkLoRaResponse();
    return;
  }

  // Kalau gate sedang lockdown, tolak semua tap
  if (isLocked) {
    // Tetap dengerin LoRa untuk CMD_UNLOCK
    checkLoRaResponse();
    delay(100);
    return;
  }

  // Scan kartu (non-blocking, timeout 500ms)
  checkLoRaResponse();   // Cek LoRa sebelum scan NFC — tangkap LOCKDOWN/UNLOCK
  uint8_t uid[7] = {0};
  uint8_t uidLen = 0;
  if (!nfc.readPassiveTargetID(PN532_MIFARE_ISO14443A, uid, &uidLen, NFC_READ_TIMEOUT_MS)) {
    // "Tidak ada kartu" BUKAN kerusakan reader. Library mengembalikan false
    // juga saat medan RF kosong (Adafruit_PN532.cpp sendCommandCheckAck
    // timeout), yang merupakan kondisi normal. Jadi hasil ini hanya dipakai
    // untuk mendeteksi kartu yang diangkat — bukan untuk menilai kesehatan
    // reader. Kesehatan reader diuji lewat probe firmware di bawah.
    if (++missCount >= MISS_RESET) { cardPresent = false; missCount = 0; }
    // Reader benar-benar absen gagal seketika (tanpa menunggu timeout),
    // sehingga loop berputar rapat; jeda ini mencegah serial kebanjiran.
    if (!nfc_ready) delay(NFC_ABSENT_DELAY_MS);
    return;
  }
  missCount = 0;
  nfc_ready = true;

  // ── Penjaga 1: kartu masih menempel = bukan tap baru ─────
  // Tanpa ini, kartu yang ditinggal di reader mengirim TAP terus-menerus.
  if (cardPresent && (memcmp(uid, lastUid, 4) == 0)) {
    if (millis() - lastHeldLog > 700) {
      Serial.printf("[HELD] UID %02X%02X%02X%02X masih di reader — angkat untuk tap baru\n",
                    uid[0], uid[1], uid[2], uid[3]);
      lastHeldLog = millis();
    }
    return;
  }

  memcpy(lastUid, uid, 4);
  cardPresent = true;
  lastUidMs   = millis();

  // ── Penjaga 2: UID sama < 30 detik = tailgating ──────────
  // anomaly.py:28 menganggap tap ulang < 30 detik sebagai TAILGATING
  // severity high → lockdown gate permanen. Jadi jangan kirim sama sekali;
  // lebih baik gate diam daripada gate terkunci karena kartu di-tap dua kali.
  if (haveLastTap && (memcmp(uid, lastTapUid, 4) == 0) &&
      (millis() - lastTapMs < RETAP_COOLDOWN_MS)) {
    Serial.printf("[SKIP] UID %02X%02X%02X%02X tap ulang %lus lalu (cooldown 30s)\n",
                  uid[0], uid[1], uid[2], uid[3],
                  (millis() - lastTapMs) / 1000);
    alreadyTappedFeedback();
    return;
  }

  memcpy(lastTapUid, uid, 4);
  lastTapMs   = millis();
  haveLastTap = true;
  memcpy(pendingUid, uid, 4);

  // Kirim TAP_REQUEST — random jitter agar tidak tabrakan dengan gate lain
  String packet = buildTapPacket(uid, uidLen);
  delay(random(10, 81));
  Serial.printf("[TX] %s\n", packet.c_str());

  LoRa.beginPacket();
  LoRa.print(packet);
  LoRa.endPacket();
  LoRa.receive();

  lastPacket    = packet;
  waitingResponse = true;
  tapSentAt       = millis();
  retryCount      = 0;
  Serial.println("[WAIT] Menunggu response RPi...");
}
