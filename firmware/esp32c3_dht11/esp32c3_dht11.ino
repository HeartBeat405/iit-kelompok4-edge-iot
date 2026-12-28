/*
 * Firmware Node Sensor ESP32-C3 + DHT11 + OLED 0.42" SSD1306 (Kelompok 4)
 * Infrastruktur IoT Edge-Cloud Berbasis MQTT untuk Pemantauan Suhu & Kelembapan Ruangan
 *
 * Fitur wajib:
 *  - ESP-IDF native mqtt_client.h (esp_mqtt_client bawaan ESP32 Arduino Core 3.x)
 *    mendukung publish/subscribe QoS 1, TLS 1.3 (mqtts://), Keep-Alive 30s, dan LWT.
 *  - OLED 0.42" SSD1306 72x40 (U8g2) pada I2C SDA=GPIO 5, SCL=GPIO 6.
 *  - DHT11 pada DATA=GPIO 3 dengan driver raw micros() (stabil di arsitektur RISC-V ESP32-C3).
 *  - LED peringatan lokal bawaan GPIO 8 (active LOW: menyala saat suhu >= 30.0 C, padam < 29.0 C).
 *  - Tampilan OLED: suhu, kelembapan, status ALERT/OK, dan koneksi "MQTT:OK" / "MQTT:OFF".
 *
 * Library Arduino yang dibutuhkan:
 *  - Board: ESP32 Arduino Core 3.x (esp32c3)
 *  - U8g2 (by oliver)
 */

#include <Arduino.h>
#include <WiFi.h>
#include <Wire.h>
#include <sys/time.h>
#include <U8g2lib.h>
#include <mqtt_client.h>

// ===================== KONFIGURASI JARINGAN & MQTT =====================
static const char* WIFI_SSID     = "NAMA_WIFI_ANDA";
static const char* WIFI_PASS     = "PASSWORD_WIFI_ANDA";

// Alamat Broker Edge Mosquitto TLS 1.3 (ganti IP sesuai PC/Raspberry Pi Edge)
static const char* MQTT_URI      = "mqtts://192.168.1.100:8883";
static const char* MQTT_USER     = "node_esp32_01";
static const char* MQTT_PASS     = "esp32_01_pass";
static const char* NODE_ID       = "esp32_01";

static const char* TOPIC_TELE    = "kel4/rs01/esp32_01/telemetri";
static const char* TOPIC_STATUS  = "kel4/rs01/esp32_01/status";
static const char* TOPIC_CONFIG  = "kel4/rs01/konfigurasi";

// Salin isi edge/mosquitto/certs/ca.crt hasil scripts/gen_certs.sh ke sini
static const char* CA_CERT_PEM = R"EOF(
-----BEGIN CERTIFICATE-----
PASTE_ISI_CA_CRT_DARI_EDGE_MOSQUITTO_CERTS_CA_CRT_DI_SINI
-----END CERTIFICATE-----
)EOF";

// ===================== PINOUT FISIK ESP32-C3 =====================
static constexpr uint8_t PIN_OLED_SDA = 5;
static constexpr uint8_t PIN_OLED_SCL = 6;
static constexpr uint8_t PIN_DHT11    = 3;
static constexpr uint8_t PIN_LED_WARN = 8; // Active LOW (LOW = ON, HIGH = OFF)

// ===================== PARAMETER OPERASIONAL =====================
static constexpr uint32_t READ_INTERVAL_MS  = 5000;  // 5 detik
static constexpr float    ANOMALY_THRESHOLD = 30.0f; // >= 30.0 C -> ALERT
static constexpr float    HYSTERESIS        = 1.0f;  // < 29.0 C  -> OK
static constexpr float    CLEAR_THRESHOLD   = ANOMALY_THRESHOLD - HYSTERESIS;

// OLED 0.42" SSD1306 72x40 Hardware I2C
U8G2_SSD1306_72X40_ER_F_HW_I2C u8g2(U8G2_R0, U8X8_PIN_NONE);

static esp_mqtt_client_handle_t mqttClient = nullptr;
static volatile bool mqttConnected = false;
static bool alarmActive = false;
static uint32_t seqCounter = 0;
static uint32_t lastReadMs = 0;
static float lastTemp = 0.0f;
static int lastHum = 0;
static bool hasValidReading = false;

// ===================== DRIVER RAW MICROS() DHT11 (RISC-V SAFE) =====================
static int waitPinState(uint8_t pin, int targetState, uint32_t timeoutUs) {
  uint32_t start = micros();
  while (digitalRead(pin) != targetState) {
    if ((micros() - start) > timeoutUs) {
      return -1;
    }
  }
  return (int)(micros() - start);
}

static bool readDHT11Raw(uint8_t pin, float& outTemp, int& outHum) {
  uint8_t data[5] = {0, 0, 0, 0, 0};

  // Start signal: tarik LOW >= 18 ms, lalu HIGH 20-40 us
  pinMode(pin, OUTPUT);
  digitalWrite(pin, LOW);
  delay(20);
  digitalWrite(pin, HIGH);
  delayMicroseconds(30);
  pinMode(pin, INPUT_PULLUP);

  // Fase kritis timing 40-bit: matikan sementara interrupt di ESP32-C3
  noInterrupts();

  // Respon DHT11: LOW ~80us -> HIGH ~80us -> LOW mulai bit pertama
  if (waitPinState(pin, LOW, 120) < 0 ||
      waitPinState(pin, HIGH, 120) < 0 ||
      waitPinState(pin, LOW, 120) < 0) {
    interrupts();
    return false;
  }

  // Baca 40 bit (5 byte)
  for (int i = 0; i < 40; i++) {
    if (waitPinState(pin, HIGH, 100) < 0) {
      interrupts();
      return false;
    }
    int highDur = waitPinState(pin, LOW, 120);
    if (highDur < 0) {
      interrupts();
      return false;
    }
    data[i / 8] <<= 1;
    if (highDur > 45) { // ~26-28us = '0', ~70us = '1'
      data[i / 8] |= 1;
    }
  }

  interrupts();

  // Validasi checksum 8-bit
  uint8_t checksum = (uint8_t)(data[0] + data[1] + data[2] + data[3]);
  if (checksum != data[4]) {
    return false;
  }

  outHum  = (int)data[0];
  outTemp = (float)data[2] + ((float)data[3] * 0.1f);
  return true;
}

// ===================== UTILITAS WAKTU & TAMPILAN OLED =====================
static int64_t getEpochMillis() {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  return ((int64_t)tv.tv_sec * 1000LL) + ((int64_t)tv.tv_usec / 1000LL);
}

static void updateLocalLed(float suhu) {
  if (!alarmActive && suhu >= ANOMALY_THRESHOLD) {
    alarmActive = true;
    digitalWrite(PIN_LED_WARN, LOW); // Active LOW -> NYALA
  } else if (alarmActive && suhu < CLEAR_THRESHOLD) {
    alarmActive = false;
    digitalWrite(PIN_LED_WARN, HIGH); // Active LOW -> PADAM
  }
}

static void renderOLED() {
  char line1[24];
  char line2[24];
  char line3[24];

  if (hasValidReading) {
    snprintf(line1, sizeof(line1), "T:%.1fC", lastTemp);
    snprintf(line2, sizeof(line2), "H:%d%% %s", lastHum, alarmActive ? "ALERT" : "OK");
  } else {
    snprintf(line1, sizeof(line1), "T:--.-C");
    snprintf(line2, sizeof(line2), "H:--%% WAIT");
  }
  snprintf(line3, sizeof(line3), "%s", mqttConnected ? "MQTT:OK" : "MQTT:OFF");

  u8g2.clearBuffer();
  u8g2.setFont(u8g2_font_6x12_tr);
  u8g2.drawStr(0, 11, line1);
  u8g2.drawStr(0, 24, line2);
  u8g2.drawStr(0, 38, line3);
  u8g2.sendBuffer();
}

// ===================== ESP-IDF NATIVE MQTT EVENT HANDLER =====================
static void mqttEventHandler(void* handler_args, esp_event_base_t base, int32_t event_id, void* event_data) {
  esp_mqtt_event_handle_t event = (esp_mqtt_event_handle_t)event_data;

  switch ((esp_mqtt_event_id_t)event_id) {
    case MQTT_EVENT_CONNECTED: {
      mqttConnected = true;
      Serial.println("[MQTT] Terhubung ke mosquitto-edge (TLS 1.3)");

      // Publish status online (QoS 1, retain=1)
      const char* onlinePayload = "{\"node_id\":\"esp32_01\",\"status\":\"online\"}";
      esp_mqtt_client_publish(mqttClient, TOPIC_STATUS, onlinePayload, 0, 1, 1);

      // Subscribe topik konfigurasi (QoS 1)
      esp_mqtt_client_subscribe(mqttClient, TOPIC_CONFIG, 1);
      renderOLED();
      break;
    }

    case MQTT_EVENT_DISCONNECTED:
      mqttConnected = false;
      Serial.println("[MQTT] Terputus dari mosquitto-edge");
      renderOLED();
      break;

    case MQTT_EVENT_PUBLISHED:
      Serial.printf("[MQTT] PUBACK QoS 1 diterima (msg_id=%d)\n", event->msg_id);
      break;

    case MQTT_EVENT_DATA:
      Serial.printf("[MQTT] Pesan masuk [%.*s]: %.*s\n",
                    event->topic_len, event->topic,
                    event->data_len, event->data);
      break;

    case MQTT_EVENT_ERROR:
      Serial.println("[MQTT] Terjadi error transport/TLS");
      break;

    default:
      break;
  }
}

static void initMqttClient() {
  static const char* lwtPayload = "{\"node_id\":\"esp32_01\",\"status\":\"offline\"}";

  esp_mqtt_client_config_t mqtt_cfg = {};
  mqtt_cfg.broker.address.uri = MQTT_URI;
  mqtt_cfg.broker.verification.certificate = CA_CERT_PEM;

  mqtt_cfg.credentials.client_id = NODE_ID;
  mqtt_cfg.credentials.username  = MQTT_USER;
  mqtt_cfg.credentials.authentication.password = MQTT_PASS;

  mqtt_cfg.session.keepalive = 30;
  mqtt_cfg.session.disable_clean_session = false;
  mqtt_cfg.session.last_will.topic  = TOPIC_STATUS;
  mqtt_cfg.session.last_will.msg    = lwtPayload;
  mqtt_cfg.session.last_will.msg_len = strlen(lwtPayload);
  mqtt_cfg.session.last_will.qos    = 1;
  mqtt_cfg.session.last_will.retain = 1;

  mqttClient = esp_mqtt_client_init(&mqtt_cfg);
  esp_mqtt_client_register_event(mqttClient, MQTT_EVENT_ANY, mqttEventHandler, nullptr);
  esp_mqtt_client_start(mqttClient);
}

// ===================== SETUP & LOOP =====================
void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println("\n=== Node ESP32-C3 + DHT11 (Kelompok 4) ===");

  // Inisialisasi LED peringatan lokal (GPIO 8, active LOW -> HIGH = padam)
  pinMode(PIN_LED_WARN, OUTPUT);
  digitalWrite(PIN_LED_WARN, HIGH);

  // Inisialisasi OLED 0.42" SSD1306 72x40 (SDA=GPIO 5, SCL=GPIO 6)
  Wire.begin(PIN_OLED_SDA, PIN_OLED_SCL);
  u8g2.begin();
  renderOLED();

  // Koneksi Wi-Fi
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.print("[WiFi] Menghubungkan");
  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
  }
  Serial.printf("\n[WiFi] Terhubung! IP: %s\n", WiFi.localIP().toString().c_str());

  // Sinkronisasi waktu NTP untuk timestamp epoch ms
  configTime(7 * 3600, 0, "pool.ntp.org", "time.nist.gov");

  // Mulai ESP-IDF native MQTT client (TLS 1.3 + QoS 1 + LWT)
  initMqttClient();
}

void loop() {
  uint32_t now = millis();
  if (now - lastReadMs >= READ_INTERVAL_MS) {
    lastReadMs = now;

    float suhu = 0.0f;
    int kelembapan = 0;
    if (readDHT11Raw(PIN_DHT11, suhu, kelembapan)) {
      lastTemp = suhu;
      lastHum  = kelembapan;
      hasValidReading = true;

      updateLocalLed(suhu);
      renderOLED();

      if (mqttConnected && mqttClient != nullptr) {
        seqCounter++;
        int64_t tsMs = getEpochMillis();

        char payload[160];
        snprintf(
            payload,
            sizeof(payload),
            "{\"node_id\":\"%s\",\"seq\":%lu,\"ts\":%lld,\"suhu\":%.1f,\"kelembapan\":%d}",
            NODE_ID,
            (unsigned long)seqCounter,
            (long long)tsMs,
            suhu,
            kelembapan);

        // Publish dengan QoS 1 (native ESP-IDF esp_mqtt_client)
        int msgId = esp_mqtt_client_publish(mqttClient, TOPIC_TELE, payload, 0, 1, 0);
        Serial.printf("[PUB] msg_id=%d topic=%s payload=%s\n", msgId, TOPIC_TELE, payload);
      } else {
        Serial.printf("[LOCAL] Suhu=%.1fC Hum=%d%% (MQTT:OFF)\n", suhu, kelembapan);
      }
    } else {
      Serial.println("[DHT11] Pembacaan gagal (checksum/timeout), mencoba ulang siklus berikutnya...");
      renderOLED();
    }
  }
}
