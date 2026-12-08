import os
import sqlite3
import time
from pathlib import Path

import requests


# ======================================================
# CONFIG
# ======================================================
# Phenikaa University - Nguyen Trac, Duong Noi, Ha Noi
LATITUDE = float(os.getenv("AIRVIEW_LATITUDE", "20.96110"))
LONGITUDE = float(os.getenv("AIRVIEW_LONGITUDE", "105.74746"))

API_URL = "https://api.open-meteo.com/v1/forecast"

DB_PATH = (
    Path(__file__).resolve().parent
    / "environment.db"
)

FORECAST_HOURS = 6

DB_TIMEOUT_SECONDS = 10.0
DB_BUSY_TIMEOUT_MS = 10000
DB_WRITE_RETRIES = 3
DB_RETRY_DELAYS = (1, 2)


# ======================================================
# DATABASE HELPERS
# ======================================================

def _is_busy_error(error):

    message = str(error).lower()

    return (
        "database is locked" in message
        or "database is busy" in message
        or "locked" in message
        or "busy" in message
    )


def _run_db_write(operation):

    last_error = None

    for attempt in range(1, DB_WRITE_RETRIES + 1):

        conn = None

        try:

            conn = sqlite3.connect(
                DB_PATH,
                timeout=DB_TIMEOUT_SECONDS
            )

            conn.execute(
                f"PRAGMA busy_timeout = {DB_BUSY_TIMEOUT_MS}"
            )

            operation(conn)

            conn.commit()

            return

        except sqlite3.OperationalError as error:

            last_error = error

            if conn is not None:

                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass

            if (
                _is_busy_error(error)
                and attempt < DB_WRITE_RETRIES
            ):

                delay = DB_RETRY_DELAYS[attempt - 1]

                print(
                    f"[DB BUSY] attempt "
                    f"{attempt}/{DB_WRITE_RETRIES}: "
                    f"{error}; retry in {delay}s"
                )

                time.sleep(delay)

                continue

            raise

        except Exception:

            if conn is not None:

                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass

            raise

        finally:

            if conn is not None:
                conn.close()

    if last_error is not None:
        raise last_error


# ======================================================
# FETCH WEATHER
# ======================================================

def fetch_weather():

    params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,

        "current": ",".join([
            "temperature_2m",
            "relative_humidity_2m",
            "surface_pressure",
            "precipitation",
            "rain",
            "cloud_cover",
            "wind_speed_10m",
            "weather_code",
        ]),

        "hourly": ",".join([
            "temperature_2m",
            "relative_humidity_2m",
            "surface_pressure",
            "precipitation_probability",
            "precipitation",
            "rain",
            "cloud_cover",
            "wind_speed_10m",
            "weather_code",
        ]),

        "forecast_days": 2,

        # QUAN TRONG:
        # Sensor database dang dung UTC
        "timezone": "UTC",
    }

    response = requests.get(
        API_URL,
        params=params,
        timeout=10
    )

    response.raise_for_status()

    return response.json()


# ======================================================
# SAVE CURRENT WEATHER
# ======================================================

def save_current_weather(data):

    current = data["current"]

    def operation(conn):

        conn.execute(
            """
            INSERT INTO weather_current (
                weather_time,
                temperature,
                humidity,
                surface_pressure,
                precipitation,
                rain,
                cloud_cover,
                wind_speed,
                weather_code
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                current.get("time"),
                current.get("temperature_2m"),
                current.get("relative_humidity_2m"),
                current.get("surface_pressure"),
                current.get("precipitation"),
                current.get("rain"),
                current.get("cloud_cover"),
                current.get("wind_speed_10m"),
                current.get("weather_code"),
            ),
        )

    _run_db_write(operation)


# ======================================================
# SAVE FORECAST
# ======================================================

def save_forecast(data):

    hourly = data["hourly"]

    current_time = data["current"]["time"]

    future_indexes = []

    for i, forecast_time in enumerate(
        hourly["time"]
    ):

        if forecast_time > current_time:
            future_indexes.append(i)

        if len(future_indexes) >= FORECAST_HOURS:
            break

    def operation(conn):

        for i in future_indexes:

            conn.execute(
                """
                INSERT INTO weather_forecast (
                    forecast_time,
                    temperature,
                    humidity,
                    surface_pressure,
                    rain_probability,
                    precipitation,
                    cloud_cover,
                    wind_speed,
                    weather_code
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    hourly["time"][i],
                    hourly["temperature_2m"][i],
                    hourly["relative_humidity_2m"][i],
                    hourly["surface_pressure"][i],
                    hourly[
                        "precipitation_probability"
                    ][i],
                    hourly["precipitation"][i],
                    hourly["cloud_cover"][i],
                    hourly["wind_speed_10m"][i],
                    hourly["weather_code"][i],
                ),
            )

    _run_db_write(operation)


# ======================================================
# DISPLAY
# ======================================================

def print_current_weather(data):

    current = data["current"]

    print()
    print("========== CURRENT WEATHER ==========")

    print(
        "Time             :",
        current.get("time")
    )

    print(
        "Temperature      :",
        current.get("temperature_2m"),
        "C"
    )

    print(
        "Humidity         :",
        current.get("relative_humidity_2m"),
        "%"
    )

    print(
        "Surface pressure :",
        current.get("surface_pressure"),
        "hPa"
    )

    print(
        "Rain             :",
        current.get("rain"),
        "mm"
    )

    print(
        "Cloud cover      :",
        current.get("cloud_cover"),
        "%"
    )


# ======================================================
# MAIN
# ======================================================

def main():

    print("Dang lay du lieu Open-Meteo...")

    try:

        data = fetch_weather()

        print_current_weather(data)

        save_current_weather(data)

        print(
            "[DB OK] Saved current weather"
        )

        save_forecast(data)

        print(
            f"[DB OK] Saved "
            f"{FORECAST_HOURS} forecast records"
        )

        print()
        print("Weather API + SQLite: OK")


    except requests.RequestException as e:

        print(
            f"Weather API ERROR: {e}"
        )


    except sqlite3.Error as e:

        print(
            f"SQLite ERROR: {e}"
        )


    except Exception as e:

        print(
            f"PROGRAM ERROR: {e}"
        )


if __name__ == "__main__":
    main()
