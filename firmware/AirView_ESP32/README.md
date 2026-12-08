# AirView ESP32 — baseline firmware

This is the earlier fixed-interval AirView firmware, not the current research firmware. The public copy changes only the storage of Wi-Fi credentials and the broker address. Research-specific telemetry and remote debugging are not included.

## Setup

1. Open `AirView_ESP32.ino` in Arduino IDE with the ESP32 board package installed. Select the board corresponding to your hardware.
2. Install PubSubClient, Adafruit AHTX0 and Adafruit BMP280 Library (including their required dependencies). Wire and WiFi are provided by the ESP32 Arduino core. BH1750 and PMS7003 are handled directly over I2C and UART respectively.
3. Copy `secrets.example.h` to `secrets.h` in this directory. Set the Wi-Fi SSID, password and Raspberry Pi broker address. Never commit `secrets.h`.
4. Confirm the broker is reachable on the local network, port 1883, topic `environment/node01/telemetry`. This baseline uses plain MQTT without authentication or TLS; use only on a trusted, isolated network. Do not expose the broker to the internet.
5. Compile and upload to your own ESP32. Serial monitor: 115200 baud.

## Hardware connections (ESP32 pin numbers)

| Sensor | Interface | Pin/address |
| --- | --- | --- |
| AHT20 | I2C | SDA 21, SCL 22 |
| BMP280 | I2C | SDA 21, SCL 22; 0x76 or 0x77 |
| BH1750 | I2C | SDA 21, SCL 22; 0x23 |
| PMS7003 | UART2, 9600 8N1 | ESP32 RX 16, TX 17 |
| Rain sensor | Digital input, active low | GPIO 27 |

Check the supply and logic voltage requirements of your actual sensor modules before wiring.

## Telemetry and limitations

The main loop ends with `delay(5000)`, so the actual sampling interval includes sensor reading and network processing time. MQTT reconnection can block sampling. The firmware uses `PubSubClient.publish()` without a publish QoS argument; this is QoS 0, not the receiver's subscription QoS 1. Invalid PMS frames are reported with null particulate values and `pms_valid=false`. This historical version sends `uptime_ms` but not `boot_id`, `sample_seq`, `sample_uptime_ms` or `device_timestamp_utc`. The gateway assigns the receive timestamp; missing research fields should remain NULL in SQLite. The public version has not been compiled or flashed as part of this packaging step.
