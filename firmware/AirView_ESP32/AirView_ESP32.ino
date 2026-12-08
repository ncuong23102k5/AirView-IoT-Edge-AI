#include <Wire.h>
#include <WiFi.h>
#include <PubSubClient.h>
#include "secrets.h"

#include <Adafruit_AHTX0.h>
#include <Adafruit_BMP280.h>

// ======================================================
// MQTT
// ======================================================


const int MQTT_PORT = 1883;

const char* MQTT_TOPIC =
  "environment/node01/telemetry";

// ======================================================
// PIN CONFIG
// ======================================================

#define SDA_PIN 21
#define SCL_PIN 22

#define BH1750_ADDR 0x23

#define PMS_RX 16
#define PMS_TX 17

#define RAIN_PIN 27

// ======================================================
// SENSOR OBJECTS
// ======================================================

Adafruit_AHTX0 aht;
Adafruit_BMP280 bmp;

HardwareSerial pmsSerial(2);

bool ahtOK = false;
bool bmpOK = false;
bool bhOK = false;

// ======================================================
// WIFI + MQTT
// ======================================================

WiFiClient espClient;
PubSubClient mqttClient(espClient);

// ======================================================
// WIFI CONNECTION
// ======================================================

void connectWiFi() {

  if (WiFi.status() == WL_CONNECTED) {
    return;
  }

  Serial.println();
  Serial.print("Dang ket noi WiFi: ");
  Serial.println(WIFI_SSID);

  WiFi.mode(WIFI_STA);

  WiFi.begin(
    WIFI_SSID,
    WIFI_PASSWORD
  );

  unsigned long startAttempt = millis();

  while (
    WiFi.status() != WL_CONNECTED
  ) {

    delay(500);

    Serial.print(".");

    if (
      millis() - startAttempt > 20000
    ) {

      Serial.println();
      Serial.println(
        "WiFi: KET NOI THAT BAI"
      );

      return;
    }
  }

  Serial.println();
  Serial.println(
    "WiFi: DA KET NOI"
  );

  Serial.print(
    "ESP32 IP: "
  );

  Serial.println(
    WiFi.localIP()
  );

  Serial.print(
    "RSSI: "
  );

  Serial.print(
    WiFi.RSSI()
  );

  Serial.println(
    " dBm"
  );
}

// ======================================================
// MQTT CONNECTION
// ======================================================

void connectMQTT() {

  if (
    WiFi.status()
    != WL_CONNECTED
  ) {
    return;
  }

  while (
    !mqttClient.connected()
  ) {

    Serial.print(
      "Dang ket noi MQTT..."
    );

    String clientId =
      "esp32_node_01_";

    uint32_t chipId =
      (uint32_t)(
        ESP.getEfuseMac()
        &
        0xFFFFFFFF
      );

    clientId +=
      String(
        chipId,
        HEX
      );

    if (
      mqttClient.connect(
        clientId.c_str()
      )
    ) {

      Serial.println(
        "OK"
      );

    }

    else {

      Serial.print(
        "THAT BAI, rc="
      );

      Serial.println(
        mqttClient.state()
      );

      delay(2000);
    }
  }
}

// ======================================================
// BH1750
// ======================================================

bool initBH1750() {

  Wire.beginTransmission(
    BH1750_ADDR
  );

  Wire.write(0x10);

  return
    Wire.endTransmission()
    == 0;
}

float readBH1750() {

  Wire.requestFrom(
    BH1750_ADDR,
    2
  );

  if (
    Wire.available() == 2
  ) {

    uint16_t raw =
      ((uint16_t)Wire.read() << 8);

    raw |= Wire.read();

    return raw / 1.2;
  }

  return -1;
}

// ======================================================
// PMS7003
// ======================================================

bool readPMS7003(
  uint16_t &pm1,
  uint16_t &pm25,
  uint16_t &pm10
) {

  static uint8_t buffer[32];

  while (
    pmsSerial.available()
  ) {

    if (
      pmsSerial.read() != 0x42
    ) {
      continue;
    }

    if (
      pmsSerial.peek() != 0x4D
    ) {
      continue;
    }

    buffer[0] = 0x42;

    size_t count =
      pmsSerial.readBytes(
        buffer + 1,
        31
      );

    if (
      count != 31
    ) {
      return false;
    }

    if (
      buffer[1] != 0x4D
    ) {
      return false;
    }

    uint16_t checksum = 0;

    for (
      int i = 0;
      i < 30;
      i++
    ) {

      checksum +=
        buffer[i];
    }

    uint16_t receivedChecksum =
      ((uint16_t)buffer[30] << 8)
      |
      buffer[31];

    if (
      checksum
      != receivedChecksum
    ) {

      Serial.println(
        "PMS7003: LOI CHECKSUM"
      );

      return false;
    }

    pm1 =
      ((uint16_t)buffer[10] << 8)
      |
      buffer[11];

    pm25 =
      ((uint16_t)buffer[12] << 8)
      |
      buffer[13];

    pm10 =
      ((uint16_t)buffer[14] << 8)
      |
      buffer[15];

    return true;
  }

  return false;
}

// ======================================================
// SETUP
// ======================================================

void setup() {

  Serial.begin(115200);

  delay(1000);

  Serial.println();
  Serial.println(
    "================================"
  );

  Serial.println(
    " HE THONG GIAM SAT MOI TRUONG"
  );

  Serial.println(
    "================================"
  );

  // ====================================================
  // WIFI
  // ====================================================

  connectWiFi();

  // ====================================================
  // MQTT
  // ====================================================

  mqttClient.setServer(
    MQTT_SERVER,
    MQTT_PORT
  );

  mqttClient.setBufferSize(
    512
  );

  mqttClient.setKeepAlive(
    30
  );

  connectMQTT();

  // ====================================================
  // I2C
  // ====================================================

  Wire.begin(
    SDA_PIN,
    SCL_PIN
  );

  // ====================================================
  // AHT20
  // ====================================================

  if (
    aht.begin()
  ) {

    ahtOK = true;

    Serial.println(
      "AHT20     : OK"
    );

  }

  else {

    Serial.println(
      "AHT20     : KHONG TIM THAY"
    );
  }

  // ====================================================
  // BMP280
  // ====================================================

  if (
    bmp.begin(0x76)
  ) {

    bmpOK = true;

    Serial.println(
      "BMP280    : OK (0x76)"
    );

  }

  else if (
    bmp.begin(0x77)
  ) {

    bmpOK = true;

    Serial.println(
      "BMP280    : OK (0x77)"
    );

  }

  else {

    Serial.println(
      "BMP280    : KHONG TIM THAY"
    );
  }

  // ====================================================
  // BH1750
  // ====================================================

  bhOK =
    initBH1750();

  if (
    bhOK
  ) {

    Serial.println(
      "BH1750    : OK"
    );

  }

  else {

    Serial.println(
      "BH1750    : KHONG TIM THAY"
    );
  }

  // ====================================================
  // PMS7003
  // ====================================================

  pmsSerial.begin(
    9600,
    SERIAL_8N1,
    PMS_RX,
    PMS_TX
  );

  delay(2000);

  Serial.println(
    "PMS7003   : UART DA KHOI TAO"
  );

  // ====================================================
  // RAIN
  // ====================================================

  pinMode(
    RAIN_PIN,
    INPUT
  );

  Serial.println(
    "RAIN      : GPIO27 DA KHOI TAO"
  );

  Serial.println(
    "================================"
  );
}

// ======================================================
// LOOP
// ======================================================

void loop() {

  // ====================================================
  // CONNECTION CHECK
  // ====================================================

  if (
    WiFi.status()
    != WL_CONNECTED
  ) {

    connectWiFi();
  }

  if (
    !mqttClient.connected()
  ) {

    connectMQTT();
  }

  mqttClient.loop();

  // ====================================================
  // VARIABLES
  // ====================================================

  float temperatureValue =
    -999;

  float humidityValue =
    -999;

  float pressureValue =
    -999;

  float lightValue =
    -999;

  uint16_t pm1 = 0;
  uint16_t pm25 = 0;
  uint16_t pm10 = 0;

  bool pmsOK = false;

  // ====================================================
  // AHT20
  // ====================================================

  if (
    ahtOK
  ) {

    sensors_event_t humidity;
    sensors_event_t temperature;

    aht.getEvent(
      &humidity,
      &temperature
    );

    temperatureValue =
      temperature.temperature;

    humidityValue =
      humidity.relative_humidity;
  }

  // ====================================================
  // BMP280
  // ====================================================

  if (
    bmpOK
  ) {

    pressureValue =
      bmp.readPressure()
      /
      100.0F;
  }

  // ====================================================
  // BH1750
  // ====================================================

  if (
    bhOK
  ) {

    lightValue =
      readBH1750();
  }

  // ====================================================
  // PMS7003
  // ====================================================

  unsigned long start =
    millis();

  while (
    millis() - start < 2000
  ) {

    if (
      readPMS7003(
        pm1,
        pm25,
        pm10
      )
    ) {

      pmsOK = true;

      break;
    }
  }

  // ====================================================
  // RAIN
  // ====================================================

  int rainState =
    digitalRead(
      RAIN_PIN
    );

  bool isRaining =
    (
      rainState
      ==
      LOW
    );

  // ====================================================
  // SERIAL OUTPUT
  // ====================================================

  Serial.println();
  Serial.println(
    "------ DU LIEU CAM BIEN ------"
  );

  if (
    ahtOK
  ) {

    Serial.print(
      "Nhiet do     : "
    );

    Serial.print(
      temperatureValue,
      2
    );

    Serial.println(
      " C"
    );

    Serial.print(
      "Do am        : "
    );

    Serial.print(
      humidityValue,
      2
    );

    Serial.println(
      " %"
    );
  }

  if (
    bmpOK
  ) {

    Serial.print(
      "Ap suat      : "
    );

    Serial.print(
      pressureValue,
      2
    );

    Serial.println(
      " hPa"
    );
  }

  if (
    bhOK
    &&
    lightValue >= 0
  ) {

    Serial.print(
      "Anh sang     : "
    );

    Serial.print(
      lightValue,
      2
    );

    Serial.println(
      " lux"
    );
  }

  if (
    pmsOK
  ) {

    Serial.print(
      "PM1.0        : "
    );

    Serial.print(
      pm1
    );

    Serial.println(
      " ug/m3"
    );

    Serial.print(
      "PM2.5        : "
    );

    Serial.print(
      pm25
    );

    Serial.println(
      " ug/m3"
    );

    Serial.print(
      "PM10         : "
    );

    Serial.print(
      pm10
    );

    Serial.println(
      " ug/m3"
    );

  }

  else {

    Serial.println(
      "PMS7003      : DATA INVALID"
    );
  }

  Serial.print(
    "Mua          : "
  );

  Serial.println(
    isRaining
    ?
    "CO"
    :
    "KHONG"
  );

  // ====================================================
  // JSON
  // ====================================================

  String json =
    "{";

  json +=
    "\"device_id\":\"esp32_node_01\"";

  json +=
    ",\"temperature\":";

  json +=
    String(
      temperatureValue,
      2
    );

  json +=
    ",\"humidity\":";

  json +=
    String(
      humidityValue,
      2
    );

  json +=
    ",\"pressure\":";

  json +=
    String(
      pressureValue,
      2
    );

  json +=
    ",\"light\":";

  json +=
    String(
      lightValue,
      2
    );

  // ====================================================
  // PM:
  // Neu PMS loi -> gui null
  // KHONG gui 0 gia
  // ====================================================

  json +=
    ",\"pm1\":";

  if (
    pmsOK
  ) {

    json +=
      String(pm1);

  }

  else {

    json +=
      "null";
  }


  json +=
    ",\"pm25\":";

  if (
    pmsOK
  ) {

    json +=
      String(pm25);

  }

  else {

    json +=
      "null";
  }


  json +=
    ",\"pm10\":";

  if (
    pmsOK
  ) {

    json +=
      String(pm10);

  }

  else {

    json +=
      "null";
  }


  json +=
    ",\"rain\":";

  json +=
    isRaining
    ?
    "true"
    :
    "false";


  json +=
    ",\"pms_valid\":";

  json +=
    pmsOK
    ?
    "true"
    :
    "false";


  json +=
    ",\"wifi_rssi\":";

  json +=
    String(
      WiFi.RSSI()
    );


  json +=
    ",\"uptime_ms\":";

  json +=
    String(
      millis()
    );


  json +=
    "}";

  // ====================================================
  // SERIAL JSON
  // ====================================================

  Serial.println();

  Serial.println(
    "------ JSON ------"
  );

  Serial.println(
    json
  );

  // ====================================================
  // MQTT PUBLISH
  // ====================================================

  bool sent = false;

  if (
    mqttClient.connected()
  ) {

    sent =
      mqttClient.publish(
        MQTT_TOPIC,
        json.c_str()
      );
  }

  Serial.print(
    "MQTT SEND : "
  );

  Serial.println(
    sent
    ?
    "OK"
    :
    "FAILED"
  );

  Serial.println(
    "------------------"
  );

  delay(5000);
}