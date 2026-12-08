import csv
import os
import sqlite3
import tempfile
from pathlib import Path


# ======================================================
# PATH CONFIG
# ======================================================

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "environment.db"
CSV_PATH = BASE_DIR / "fused_sensor_weather.csv"


# ======================================================
# SQLITE CONFIG
# ======================================================

SQLITE_TIMEOUT_SECONDS = 30
SQLITE_BUSY_TIMEOUT_MS = 30000


# ======================================================
# FUSION QUERY
# ======================================================

FUSION_QUERY = """
SELECT
    s.id AS sensor_id,
    s.timestamp_utc AS sensor_timestamp_utc,
    s.device_id,
    s.temperature AS sensor_temperature,
    s.humidity AS sensor_humidity,
    s.pressure AS sensor_pressure,
    s.light AS sensor_light,
    s.pm1,
    s.pm25,
    s.pm10,
    s.rain AS sensor_rain,
    s.pms_valid,
    s.wifi_rssi,
    s.uptime_ms,

    w.id AS weather_id,
    w.fetched_at_utc AS weather_fetched_at_utc,
    w.weather_time AS weather_time_utc,
    w.temperature AS weather_temperature,
    w.humidity AS weather_humidity,
    w.surface_pressure AS weather_pressure,
    w.precipitation AS weather_precipitation,
    w.rain AS weather_rain,
    w.cloud_cover AS weather_cloud_cover,
    w.wind_speed AS weather_wind_speed,
    w.weather_code,

    CASE
        WHEN w.fetched_at_utc IS NULL THEN NULL
        ELSE CAST(
            (
                julianday(s.timestamp_utc)
                - julianday(w.fetched_at_utc)
            ) * 24 * 60
            AS REAL
        )
    END AS weather_age_minutes

FROM sensor_data AS s

LEFT JOIN weather_current AS w
ON w.id = (
    SELECT w2.id
    FROM weather_current AS w2
    WHERE datetime(w2.fetched_at_utc) <= datetime(s.timestamp_utc)
    ORDER BY datetime(w2.fetched_at_utc) DESC, w2.id DESC
    LIMIT 1
)

ORDER BY datetime(s.timestamp_utc) ASC, s.id ASC;
"""


# ======================================================
# SNAPSHOT
# ======================================================

def create_database_snapshot():

    fd, snapshot_path = tempfile.mkstemp(
        prefix="environment_fusion_",
        suffix=".db",
        dir="/tmp"
    )

    os.close(fd)

    source = None
    destination = None

    try:
        source = sqlite3.connect(
            DB_PATH,
            timeout=SQLITE_TIMEOUT_SECONDS
        )
        source.execute(
            f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}"
        )

        destination = sqlite3.connect(
            snapshot_path,
            timeout=SQLITE_TIMEOUT_SECONDS
        )

        source.backup(
            destination,
            pages=1000,
            sleep=0.05
        )

        destination.commit()

        return Path(snapshot_path)

    except Exception:
        try:
            Path(snapshot_path).unlink(missing_ok=True)
        except OSError:
            pass
        raise

    finally:
        if destination is not None:
            destination.close()

        if source is not None:
            source.close()


# ======================================================
# EXPORT
# ======================================================

def export_fused_csv():

    snapshot_path = None
    conn = None

    try:
        print(
            "[FUSION] Creating SQLite snapshot..."
        )

        snapshot_path = create_database_snapshot()

        print(
            f"[FUSION] Snapshot: {snapshot_path}"
        )

        conn = sqlite3.connect(
            snapshot_path,
            timeout=SQLITE_TIMEOUT_SECONDS
        )

        conn.row_factory = sqlite3.Row

        # Snapshot is private, so indexes can be created without
        # touching or locking the live environment.db.
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_fusion_sensor_timestamp
            ON sensor_data(timestamp_utc, id)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_fusion_weather_fetched
            ON weather_current(fetched_at_utc, id)
            """
        )

        conn.commit()

        cursor = conn.execute(
            FUSION_QUERY
        )

        column_names = [
            description[0]
            for description in cursor.description
        ]

        total_rows = 0
        matched_rows = 0

        with open(
            CSV_PATH,
            "w",
            newline="",
            encoding="utf-8"
        ) as csv_file:

            writer = csv.writer(
                csv_file
            )

            writer.writerow(
                column_names
            )

            for row in cursor:

                writer.writerow(
                    list(row)
                )

                total_rows += 1

                if row["weather_id"] is not None:
                    matched_rows += 1

        unmatched_rows = (
            total_rows
            - matched_rows
        )

        print(
            "======================================"
        )

        print(
            " DATA FUSION COMPLETE"
        )

        print(
            "======================================"
        )

        print(
            f"Sensor rows  : {total_rows}"
        )

        print(
            f"Matched      : {matched_rows}"
        )

        print(
            f"No weather   : {unmatched_rows}"
        )

        print(
            f"CSV          : {CSV_PATH}"
        )

        return {
            "total_sensor_rows":
                total_rows,

            "matched_rows":
                matched_rows,

            "unmatched_rows":
                unmatched_rows,

            "csv_path":
                str(CSV_PATH),
        }

    finally:

        if conn is not None:
            conn.close()

        if snapshot_path is not None:
            try:
                snapshot_path.unlink(
                    missing_ok=True
                )
            except OSError:
                pass


# ======================================================
# MAIN
# ======================================================

if __name__ == "__main__":

    export_fused_csv()
