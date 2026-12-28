#include <Arduino.h>
#include <WiFi.h>
#include <Wire.h>
#include <sys/time.h>
#include <U8g2lib.h>
#include <mqtt_client.h>

#include "secrets.h"

static const char* NODE_ID      = "esp32_01";
static const char* TOPIC_TELE   = "kel4/rs01/esp32_01/telemetri";
static const char* TOPIC_STATUS = "kel4/rs01/esp32_01/status";
static const char* TOPIC_CONFIG = "kel4/rs01/konfigurasi";

static constexpr uint8_t PIN_OLED_SDA = 5;
static constexpr uint8_t PIN_OLED_SCL = 6;
static constexpr uint8_t PIN_DHT11    = 3;
static constexpr uint8_t PIN_LED_WARN = 8;

static constexpr uint32_t READ_INTERVAL_MS  = 5000;
static constexpr float    ANOMALY_THRESHOLD = 30.0f;
static constexpr float    HYSTERESIS        = 1.0f;
static constexpr float    CLEAR_THRESHOLD   = ANOMALY_THRESHOLD - HYSTERESIS;

U8G2_SSD1306_72X40_ER_F_HW_I2C u8g2(U8G2_R0, U8X8_PIN_NONE);

static esp_mqtt_client_handle_t mqttClient = nullptr;
static const char* activeMqttUri = MQTT_URI_1;
static volatile bool mqttConnected = false;
static bool alarmActive = false;
static uint32_t seqCounter = 0;
static uint32_t lastReadMs = 0;
static float lastTemp = 0.0f;
static int lastHum = 0;
static bool hasValidReading = false;

static int waitPinState(uint8_t pin, int targetState, uint32_t timeoutUs) {
  uint32_t start = micros();
  while (digitalRead(pin) != targetState) {
    if ((micros() - start) > timeoutUs) {
      return -1;
    }
  }
  return (int)(micros() - start);
}

// Raw micros() reader to avoid timing drift on ESP32-C3 RISC-V
static bool readDHT11Raw(uint8_t pin, float& outTemp, int& outHum) {
  uint8_t data[5] = {0, 0, 0, 0, 0};

  pinMode(pin, OUTPUT);
  digitalWrite(pin, LOW);
  delay(20);
  digitalWrite(pin, HIGH);
  delayMicroseconds(30);
  pinMode(pin, INPUT_PULLUP);

  noInterrupts();

  if (waitPinState(pin, LOW, 120) < 0 ||
      waitPinState(pin, HIGH, 120) < 0 ||
      waitPinState(pin, LOW, 120) < 0) {
    interrupts();
    return false;
  }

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
    if (highDur > 45) {
      data[i / 8] |= 1;
    }
  }

  interrupts();

  uint8_t checksum = (uint8_t)(data[0] + data[1] + data[2] + data[3]);
  if (checksum != data[4]) {
    return false;
  }

  outHum  = (int)data[0];
  outTemp = (float)data[2] + ((float)data[3] * 0.1f);
  return true;
}

static int64_t getEpochMillis() {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  return ((int64_t)tv.tv_sec * 1000LL) + ((int64_t)tv.tv_usec / 1000LL);
}

static void updateLocalLed(float suhu) {
  if (!alarmActive && suhu >= ANOMALY_THRESHOLD) {
    alarmActive = true;
    digitalWrite(PIN_LED_WARN, LOW);
  } else if (alarmActive && suhu < CLEAR_THRESHOLD) {
    alarmActive = false;
    digitalWrite(PIN_LED_WARN, HIGH);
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

static void mqttEventHandler(void* handler_args, esp_event_base_t base, int32_t event_id, void* event_data) {
  esp_mqtt_event_handle_t event = (esp_mqtt_event_handle_t)event_data;

  switch ((esp_mqtt_event_id_t)event_id) {
    case MQTT_EVENT_CONNECTED: {
      mqttConnected = true;
      Serial.println("[mqtt] connected");

      const char* onlinePayload = "{\"node_id\":\"esp32_01\",\"status\":\"online\"}";
      esp_mqtt_client_publish(mqttClient, TOPIC_STATUS, onlinePayload, 0, 1, 1);
      esp_mqtt_client_subscribe(mqttClient, TOPIC_CONFIG, 1);
      renderOLED();
      break;
    }

    case MQTT_EVENT_DISCONNECTED:
      mqttConnected = false;
      Serial.println("[mqtt] disconnected");
      renderOLED();
      break;

    case MQTT_EVENT_PUBLISHED:
      Serial.printf("[mqtt] puback msg_id=%d\n", event->msg_id);
      break;

    case MQTT_EVENT_DATA:
      Serial.printf("[mqtt] recv [%.*s]: %.*s\n",
                    event->topic_len, event->topic,
                    event->data_len, event->data);
      break;

    case MQTT_EVENT_ERROR:
      Serial.println("[mqtt] transport error");
      break;

    default:
      break;
  }
}

static void initMqttClient() {
  static const char* lwtPayload = "{\"node_id\":\"esp32_01\",\"status\":\"offline\"}";

  esp_mqtt_client_config_t mqtt_cfg = {};
  mqtt_cfg.broker.address.uri = activeMqttUri;
  mqtt_cfg.broker.verification.certificate = CA_CERT_PEM;

  mqtt_cfg.credentials.client_id = NODE_ID;
  mqtt_cfg.credentials.username  = MQTT_USER;
  mqtt_cfg.credentials.authentication.password = MQTT_PASS;

  mqtt_cfg.session.keepalive = 30;
  mqtt_cfg.session.disable_clean_session = false;
  mqtt_cfg.session.last_will.topic   = TOPIC_STATUS;
  mqtt_cfg.session.last_will.msg     = lwtPayload;
  mqtt_cfg.session.last_will.msg_len = strlen(lwtPayload);
  mqtt_cfg.session.last_will.qos     = 1;
  mqtt_cfg.session.last_will.retain  = 1;

  mqttClient = esp_mqtt_client_init(&mqtt_cfg);
  esp_mqtt_client_register_event(mqttClient, MQTT_EVENT_ANY, mqttEventHandler, nullptr);
  esp_mqtt_client_start(mqttClient);
}

static bool tryConnectWiFi(const char* ssid, const char* pass, uint32_t timeoutMs) {
  if (!ssid || ssid[0] == '\0') {
    return false;
  }
  WiFi.disconnect(true);
  delay(100);
  WiFi.begin(ssid, pass);
  uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && (millis() - start) < timeoutMs) {
    delay(250);
  }
  return WiFi.status() == WL_CONNECTED;
}

static void connectWiFiWithFallback() {
  WiFi.mode(WIFI_STA);
  while (true) {
    if (tryConnectWiFi(WIFI_SSID_1, WIFI_PASS_1, 10000)) {
      activeMqttUri = MQTT_URI_1;
      Serial.printf("[wifi] ssid=%s ip=%s\n", WIFI_SSID_1, WiFi.localIP().toString().c_str());
      return;
    }
    if (tryConnectWiFi(WIFI_SSID_2, WIFI_PASS_2, 10000)) {
      activeMqttUri = MQTT_URI_2;
      Serial.printf("[wifi] ssid=%s ip=%s\n", WIFI_SSID_2, WiFi.localIP().toString().c_str());
      return;
    }
  }
}

void setup() {
  Serial.begin(115200);
  delay(500);

  pinMode(PIN_LED_WARN, OUTPUT);
  digitalWrite(PIN_LED_WARN, HIGH);

  Wire.begin(PIN_OLED_SDA, PIN_OLED_SCL);
  u8g2.begin();
  renderOLED();

  connectWiFiWithFallback();

  configTime(7 * 3600, 0, "pool.ntp.org", "time.nist.gov");
  initMqttClient();
}

void loop() {
  uint32_t now = millis();
  if (now - lastReadMs < READ_INTERVAL_MS) {
    return;
  }
  lastReadMs = now;

  float suhu = 0.0f;
  int kelembapan = 0;
  if (!readDHT11Raw(PIN_DHT11, suhu, kelembapan)) {
    Serial.println("[dht11] read failed");
    renderOLED();
    return;
  }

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

    int msgId = esp_mqtt_client_publish(mqttClient, TOPIC_TELE, payload, 0, 1, 0);
    Serial.printf("[pub] id=%d %s\n", msgId, payload);
  } else {
    Serial.printf("[local] T=%.1fC H=%d%% (offline)\n", suhu, kelembapan);
  }
}
