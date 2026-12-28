#pragma once

static const char* WIFI_SSID_1 = "primary_ssid";
static const char* WIFI_PASS_1 = "primary_password";
static const char* MQTT_URI_1  = "mqtts://192.168.1.100:8883";

static const char* WIFI_SSID_2 = "hotspot_ssid";
static const char* WIFI_PASS_2 = "hotspot_password";
static const char* MQTT_URI_2  = "mqtts://192.168.43.100:8883";

static const char* MQTT_USER = "node_esp32_01";
static const char* MQTT_PASS = "esp32_01_pass";

static const char* CA_CERT_PEM = R"EOF(
-----BEGIN CERTIFICATE-----
...
-----END CERTIFICATE-----
)EOF";
