import os
import json
import sqlite3
from pathlib import Path

import paho.mqtt.client as mqtt


# ======================================================
# CONFIG
# ======================================================

MQTT_BROKER = os.getenv("AIRVIEW_MQTT_BROKER", "localhost")

MQTT_PORT = int(os.getenv("AIRVIEW_MQTT_PORT", "1883"))

MQTT_TOPIC = os.getenv("AIRVIEW_MQTT_TOPIC", "environment/node01/telemetry")

CLIENT_ID = os.getenv("AIRVIEW_MQTT_CLIENT_ID", "raspberry_pi_gateway")

DB_PATH = (
    Path(__file__).resolve().parent
    / "environment.db"
)


# ======================================================
# SAVE DATA
# ======================================================

def save_to_database(data):

    conn = None

    try:

        # ==============================================
        # PMS VALIDATION
        # ==============================================

        pms_valid = (
            data.get("pms_valid")
            is True
        )


        if pms_valid:

            pm1 = data.get("pm1")
            pm25 = data.get("pm25")
            pm10 = data.get("pm10")

        else:

            # Missing PMS data = SQL NULL
            pm1 = None
            pm25 = None
            pm10 = None


        # ==============================================
        # DATABASE
        # ==============================================

        conn = sqlite3.connect(
            DB_PATH,
            timeout=5.0
        )

        # Nếu SQLite đang bận do process khác ghi,
        # chờ tối đa 5 giây thay vì lỗi ngay.
        conn.execute(
            "PRAGMA busy_timeout = 5000"
        )

        conn.execute(
            """
                INSERT INTO sensor_data (
                    device_id,
                    temperature,
                    humidity,
                    pressure,
                    light,
                    pm1,
                    pm25,
                    pm10,
                    rain,
                    pms_valid,
                    wifi_rssi,
                    uptime_ms,
                    boot_id,
                    sample_seq,
                    sample_uptime_ms,
                    device_timestamp_utc
                )
                VALUES (
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?
                )
                """,

            (
                    data.get(
                    "device_id"
                ),
                    data.get(
                    "temperature"
                ),
                    data.get(
                    "humidity"
                ),
                    data.get(
                    "pressure"
                ),
                    data.get(
                    "light"
                ),
                    pm1,
                    pm25,
                    pm10,
                    int(
                    bool(
                        data.get(
                            "rain",
                            False
                        )
                    )
                ),
                    int(
                    pms_valid
                ),
                    data.get(
                    "wifi_rssi"
                ),
                    data.get(
                    "uptime_ms"
                ),
                    data.get("boot_id"),
                    data.get("sample_seq"),
                    data.get("sample_uptime_ms"),
                    data.get("timestamp_utc"),
                ),
        )

        conn.commit()


        # ==============================================
        # LOG
        # ==============================================

        if pms_valid:

            pm_text = (
                f"{pm25} ug/m3"
            )

        else:

            pm_text = (
                "NULL / INVALID"
            )


        print(
            f"[DB OK] "
            f"device="
            f"{data.get('device_id')} | "
            f"T="
            f"{data.get('temperature')} C | "
            f"RH="
            f"{data.get('humidity')} % | "
            f"PM2.5="
            f"{pm_text}"
        )


    except sqlite3.Error as error:

        if conn is not None:

            try:
                conn.rollback()

            except sqlite3.Error:
                pass

        print(
            f"[DB ERROR] "
            f"{error}"
        )


    except Exception as error:

        if conn is not None:

            try:
                conn.rollback()

            except sqlite3.Error:
                pass

        print(
            f"[SAVE ERROR] "
            f"{error}"
        )


    finally:

        # Quan trọng:
        # luôn đóng SQLite connection
        # sau mỗi bản ghi MQTT.
        if conn is not None:

            conn.close()


# ======================================================
# MQTT CONNECT
# ======================================================

def on_connect(
    client,
    userdata,
    flags,
    reason_code,
    properties
):

    if reason_code == 0:

        print(
            "[MQTT] Connected"
        )

        print(
            f"[MQTT] Subscribe: "
            f"{MQTT_TOPIC}"
        )

        client.subscribe(
            MQTT_TOPIC,
            qos=1
        )

    else:

        print(
            f"[MQTT ERROR] "
            f"reason_code="
            f"{reason_code}"
        )


# ======================================================
# MQTT MESSAGE
# ======================================================

def on_message(
    client,
    userdata,
    message
):

    try:

        payload = (
            message.payload
            .decode(
                "utf-8"
            )
        )


        print()

        print(
            "----------------------------------------"
        )


        print(
            f"[MQTT RX] Topic: "
            f"{message.topic}"
        )


        print(
            f"[MQTT RX] JSON : "
            f"{payload}"
        )


        # ==============================================
        # JSON
        # ==============================================

        data = json.loads(
            payload
        )


        # ==============================================
        # BASIC VALIDATION
        # ==============================================

        if not data.get(
            "device_id"
        ):

            print(
                "[DATA ERROR] "
                "Missing device_id"
            )

            return


        save_to_database(
            data
        )


    except json.JSONDecodeError:

        print(
            "[JSON ERROR] "
            "Invalid JSON"
        )


    except UnicodeDecodeError:

        print(
            "[DECODE ERROR] "
            "Invalid UTF-8"
        )


    except Exception as error:

        print(
            f"[ERROR] "
            f"{error}"
        )


# ======================================================
# MAIN
# ======================================================

def main():

    print(
        "========================================"
    )

    print(
        " Raspberry Pi IoT Gateway"
    )

    print(
        " MQTT -> SQLite"
    )

    print(
        "========================================"
    )


    print(
        f"Broker : "
        f"{MQTT_BROKER}:"
        f"{MQTT_PORT}"
    )


    print(
        f"Topic  : "
        f"{MQTT_TOPIC}"
    )


    print(
        f"DB     : "
        f"{DB_PATH}"
    )

    print()


    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,

        client_id=CLIENT_ID
    )


    client.on_connect = (
        on_connect
    )

    client.on_message = (
        on_message
    )


    client.connect(
        MQTT_BROKER,
        MQTT_PORT,
        keepalive=60
    )


    try:

        client.loop_forever()


    except KeyboardInterrupt:

        print()

        print(
            "[SYSTEM] "
            "Stopping gateway..."
        )


    finally:

        client.disconnect()


if __name__ == "__main__":

    main()
