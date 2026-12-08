import csv
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

DB_PATH = BASE_DIR / "environment.db"
CSV_PATH = BASE_DIR / "sensor_data.csv"


def export_csv():
    with sqlite3.connect(DB_PATH) as conn:

        cursor = conn.cursor()

        cursor.execute("""
            SELECT
                id,
                timestamp_utc,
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
                uptime_ms
            FROM sensor_data
            ORDER BY id ASC
        """)

        rows = cursor.fetchall()

        column_names = [
            description[0]
            for description in cursor.description
        ]


    with open(
        CSV_PATH,
        "w",
        newline="",
        encoding="utf-8"
    ) as csv_file:

        writer = csv.writer(csv_file)

        writer.writerow(column_names)

        writer.writerows(rows)


    print(
        f"Export OK: {len(rows)} records"
    )

    print(
        f"CSV: {CSV_PATH}"
    )


if __name__ == "__main__":
    export_csv()
