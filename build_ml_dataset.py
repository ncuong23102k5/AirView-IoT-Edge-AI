#!/usr/bin/env python3
import argparse
import csv
import math
import os
import sqlite3
import tempfile
from bisect import bisect_right
from datetime import datetime, timedelta
from pathlib import Path

DEFAULT_BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = DEFAULT_BASE_DIR / "environment.db"
DEFAULT_OUTPUT_PATH = DEFAULT_BASE_DIR / "ml_pm25_hourly.csv"
DEFAULT_MIN_TOTAL_ROWS = 480
DEFAULT_MIN_VALID_RATIO = 0.90
DEFAULT_MAX_FORECAST_AGE_MINUTES = 90


def parse_db_time(value):
    if value is None:
        return None
    text = str(value).strip()
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")


def create_snapshot(source_db):
    fd, tmp_name = tempfile.mkstemp(prefix="edge_ai_snapshot_", suffix=".db")
    os.close(fd)
    snapshot_path = Path(tmp_name)

    src = None
    dst = None
    try:
        src = sqlite3.connect(
            f"file:{source_db}?mode=ro",
            uri=True,
            timeout=10.0,
        )
        src.execute("PRAGMA busy_timeout = 10000")

        dst = sqlite3.connect(snapshot_path)
        src.backup(dst)
        dst.commit()
    finally:
        if dst is not None:
            dst.close()
        if src is not None:
            src.close()

    return snapshot_path


def load_hourly_sensor(conn, min_total_rows, min_valid_ratio):
    conn.row_factory = sqlite3.Row

    # Chỉ sử dụng các giờ đã hoàn thành hoàn toàn.
    # Ví dụ nếu dữ liệu mới nhất là 15:57 UTC,
    # giờ 15:00-16:00 vẫn chưa được phép dùng làm target.
    latest_row = conn.execute(
        """
        SELECT MAX(timestamp_utc) AS latest_timestamp
        FROM sensor_data
        """
    ).fetchone()

    latest_time = parse_db_time(
        latest_row["latest_timestamp"]
    ) if latest_row else None

    complete_end = (
        latest_time.replace(
            minute=0,
            second=0,
            microsecond=0,
        )
        if latest_time is not None
        else None
    )

    rows = conn.execute(
        """
        SELECT
            strftime('%Y-%m-%d %H:00:00', timestamp_utc) AS hour_start_utc,
            COUNT(*) AS total_rows,
            SUM(
                CASE
                    WHEN pms_valid = 1
                     AND pm1 IS NOT NULL
                     AND pm25 IS NOT NULL
                     AND pm10 IS NOT NULL
                     AND pm1 >= 0
                     AND pm25 >= 0
                     AND pm10 >= 0
                     AND pm1 <= pm25
                     AND pm25 <= pm10
                    THEN 1
                    ELSE 0
                END
            ) AS valid_rows,
            AVG(
                CASE
                    WHEN pms_valid = 1
                     AND pm1 IS NOT NULL
                     AND pm25 IS NOT NULL
                     AND pm10 IS NOT NULL
                     AND pm1 >= 0
                     AND pm25 >= 0
                     AND pm10 >= 0
                     AND pm1 <= pm25
                     AND pm25 <= pm10
                    THEN pm25
                END
            ) AS pm25,
            AVG(
                CASE
                    WHEN pms_valid = 1
                     AND pm1 IS NOT NULL
                     AND pm25 IS NOT NULL
                     AND pm10 IS NOT NULL
                     AND pm1 >= 0
                     AND pm25 >= 0
                     AND pm10 >= 0
                     AND pm1 <= pm25
                     AND pm25 <= pm10
                    THEN pm10
                END
            ) AS pm10,
            AVG(
                CASE
                    WHEN temperature BETWEEN -20 AND 60
                     AND NOT (
                        timestamp_utc >= '2026-09-17 16:17:46'
                        AND timestamp_utc <= '2026-09-17 22:46:21'
                     )
                    THEN temperature
                END
            ) AS temperature,

            AVG(
                CASE
                    WHEN humidity BETWEEN 0 AND 100
                     AND NOT (
                        timestamp_utc >= '2026-09-17 16:17:46'
                        AND timestamp_utc <= '2026-09-17 22:46:21'
                     )
                    THEN humidity
                END
            ) AS humidity,

            AVG(
                CASE
                    WHEN pressure BETWEEN 850 AND 1100
                     AND NOT (
                        timestamp_utc >= '2026-09-17 16:17:46'
                        AND timestamp_utc <= '2026-09-17 22:46:21'
                     )
                    THEN pressure
                END
            ) AS pressure,

            AVG(
                CASE
                    WHEN light >= 0
                     AND NOT (
                        timestamp_utc >= '2026-09-17 16:17:46'
                        AND timestamp_utc <= '2026-09-17 22:46:21'
                     )
                    THEN light
                END
            ) AS light,
            AVG(CASE WHEN rain IS NOT NULL THEN CAST(rain AS REAL) END) AS rain_fraction,
            AVG(wifi_rssi) AS wifi_rssi
        FROM sensor_data
        GROUP BY hour_start_utc
        ORDER BY hour_start_utc ASC
        """
    ).fetchall()

    hourly = {}
    for row in rows:
        if row["hour_start_utc"] is None:
            continue

        hour_start = parse_db_time(row["hour_start_utc"])
        total_rows = int(row["total_rows"] or 0)
        valid_rows = int(row["valid_rows"] or 0)
        valid_ratio = valid_rows / total_rows if total_rows > 0 else 0.0

        valid = (
            complete_end is not None
            and hour_start < complete_end
            and total_rows >= min_total_rows
            and valid_ratio >= min_valid_ratio
            and row["pm25"] is not None
            and row["pm10"] is not None
        )

        hourly[hour_start] = {
            "hour_start": hour_start,
            "total_rows": total_rows,
            "valid_rows": valid_rows,
            "valid_ratio": valid_ratio,
            "valid": valid,
            "pm25": row["pm25"],
            "pm10": row["pm10"],
            "temperature": row["temperature"],
            "humidity": row["humidity"],
            "pressure": row["pressure"],
            "light": row["light"],
            "rain_fraction": row["rain_fraction"],
            "wifi_rssi": row["wifi_rssi"],
        }

    return hourly


def load_weather_forecasts(conn):
    conn.row_factory = sqlite3.Row

    rows = conn.execute(
        """
        SELECT
            fetched_at_utc,
            forecast_time,
            temperature,
            humidity,
            surface_pressure,
            rain_probability,
            precipitation,
            cloud_cover,
            wind_speed,
            weather_code
        FROM weather_forecast
        WHERE fetched_at_utc IS NOT NULL
          AND forecast_time IS NOT NULL
        ORDER BY forecast_time ASC,
                 fetched_at_utc ASC,
                 id ASC
        """
    ).fetchall()

    by_target = {}
    for row in rows:
        target_time = parse_db_time(row["forecast_time"])
        fetched_at = parse_db_time(row["fetched_at_utc"])
        if target_time is None or fetched_at is None:
            continue

        target_time = target_time.replace(minute=0, second=0, microsecond=0)

        item = {
            "fetched_at": fetched_at,
            "temperature": row["temperature"],
            "humidity": row["humidity"],
            "surface_pressure": row["surface_pressure"],
            "rain_probability": row["rain_probability"],
            "precipitation": row["precipitation"],
            "cloud_cover": row["cloud_cover"],
            "wind_speed": row["wind_speed"],
            "weather_code": row["weather_code"],
        }
        by_target.setdefault(target_time, []).append(item)

    indexed = {}
    for target_time, items in by_target.items():
        items.sort(key=lambda x: x["fetched_at"])
        indexed[target_time] = {
            "times": [item["fetched_at"] for item in items],
            "items": items,
        }

    return indexed


def select_forecast(forecast_index, issue_time, target_hour, max_forecast_age_minutes):
    bucket = forecast_index.get(target_hour)
    if not bucket:
        return None

    position = bisect_right(bucket["times"], issue_time) - 1
    if position < 0:
        return None

    forecast = bucket["items"][position]
    age_minutes = (issue_time - forecast["fetched_at"]).total_seconds() / 60.0

    if age_minutes < 0 or age_minutes > max_forecast_age_minutes:
        return None

    result = dict(forecast)
    result["age_minutes"] = age_minutes
    result["lead_minutes"] = (target_hour - forecast["fetched_at"]).total_seconds() / 60.0
    return result


def mean(values):
    clean = [float(v) for v in values if v is not None]
    if not clean:
        return None
    return sum(clean) / len(clean)


def build_samples(hourly, forecast_index, max_forecast_age_minutes):
    samples = []
    hours = sorted(hourly.keys())

    for source_hour in hours:
        issue_time = source_hour + timedelta(hours=1)
        target_hour = issue_time
        lag1_hour = source_hour - timedelta(hours=1)
        lag2_hour = source_hour - timedelta(hours=2)
        lag3_hour = source_hour - timedelta(hours=3)

        required_hours = [source_hour, lag1_hour, lag2_hour, lag3_hour, target_hour]
        if any(h not in hourly for h in required_hours):
            continue

        source = hourly[source_hour]
        lag1 = hourly[lag1_hour]
        lag2 = hourly[lag2_hour]
        lag3 = hourly[lag3_hour]
        target = hourly[target_hour]

        if not all(x["valid"] for x in [source, lag1, lag2, lag3, target]):
            continue

        if any(
            source[name] is None
            for name in (
                "temperature",
                "humidity",
                "pressure",
                "light",
            )
        ):
            continue

        pm25_mean_3h = mean([source["pm25"], lag1["pm25"], lag2["pm25"]])
        pm25_trend_3h = float(source["pm25"]) - float(lag2["pm25"])

        hour_value = issue_time.hour
        dow_value = issue_time.weekday()
        hour_angle = 2.0 * math.pi * hour_value / 24.0
        dow_angle = 2.0 * math.pi * dow_value / 7.0

        forecast = select_forecast(
            forecast_index,
            issue_time,
            target_hour,
            max_forecast_age_minutes,
        )
        weather_available = forecast is not None

        sample = {
            "issue_time_utc": issue_time.strftime("%Y-%m-%d %H:%M:%S"),
            "source_hour_start_utc": source_hour.strftime("%Y-%m-%d %H:%M:%S"),
            "target_hour_start_utc": target_hour.strftime("%Y-%m-%d %H:%M:%S"),
            "source_total_rows": source["total_rows"],
            "source_valid_rows": source["valid_rows"],
            "source_valid_ratio": round(source["valid_ratio"], 4),
            "target_total_rows": target["total_rows"],
            "target_valid_rows": target["valid_rows"],
            "target_valid_ratio": round(target["valid_ratio"], 4),
            "pm25_current": round(float(source["pm25"]), 3),
            "pm25_lag1": round(float(lag1["pm25"]), 3),
            "pm25_lag2": round(float(lag2["pm25"]), 3),
            "pm25_lag3": round(float(lag3["pm25"]), 3),
            "pm25_mean_3h": round(float(pm25_mean_3h), 3),
            "pm25_trend_3h": round(pm25_trend_3h, 3),
            "pm10_current": round(float(source["pm10"]), 3),
            "sensor_temperature": source["temperature"],
            "sensor_humidity": source["humidity"],
            "sensor_pressure": source["pressure"],
            "sensor_light": source["light"],
            "sensor_rain_fraction": source["rain_fraction"],
            "sensor_wifi_rssi": source["wifi_rssi"],
            "hour_sin": round(math.sin(hour_angle), 6),
            "hour_cos": round(math.cos(hour_angle), 6),
            "dow_sin": round(math.sin(dow_angle), 6),
            "dow_cos": round(math.cos(dow_angle), 6),
            "weather_available": int(weather_available),
            "forecast_fetched_at_utc": forecast["fetched_at"].strftime("%Y-%m-%d %H:%M:%S") if forecast else "",
            "forecast_age_minutes": round(forecast["age_minutes"], 1) if forecast else "",
            "forecast_lead_minutes": round(forecast["lead_minutes"], 1) if forecast else "",
            "forecast_temperature": forecast["temperature"] if forecast else "",
            "forecast_humidity": forecast["humidity"] if forecast else "",
            "forecast_pressure": forecast["surface_pressure"] if forecast else "",
            "forecast_rain_probability": forecast["rain_probability"] if forecast else "",
            "forecast_precipitation": forecast["precipitation"] if forecast else "",
            "forecast_cloud_cover": forecast["cloud_cover"] if forecast else "",
            "forecast_wind_speed": forecast["wind_speed"] if forecast else "",
            "forecast_weather_code": forecast["weather_code"] if forecast else "",
            "target_pm25_t1": round(float(target["pm25"]), 3),
        }

        samples.append(sample)

    return samples


def write_csv(samples, output_path):
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if not samples:
        raise RuntimeError("No ML samples were created. Check sensor coverage and timestamps.")

    fieldnames = list(samples[0].keys())
    with output_path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(samples)


def main():
    parser = argparse.ArgumentParser(
        description="Build leakage-safe hourly PM2.5 forecast dataset from AirView SQLite."
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--min-total-rows", type=int, default=DEFAULT_MIN_TOTAL_ROWS)
    parser.add_argument("--min-valid-ratio", type=float, default=DEFAULT_MIN_VALID_RATIO)
    parser.add_argument("--max-forecast-age-minutes", type=float, default=DEFAULT_MAX_FORECAST_AGE_MINUTES)
    args = parser.parse_args()

    db_path = args.db.expanduser().resolve()
    output_path = args.out.expanduser().resolve()

    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")

    print("[ML] Creating consistent SQLite snapshot...")
    snapshot_path = create_snapshot(db_path)
    print(f"[ML] Snapshot: {snapshot_path}")

    conn = None
    try:
        conn = sqlite3.connect(snapshot_path)

        hourly = load_hourly_sensor(
            conn,
            min_total_rows=args.min_total_rows,
            min_valid_ratio=args.min_valid_ratio,
        )
        forecast_index = load_weather_forecasts(conn)
        samples = build_samples(
            hourly,
            forecast_index,
            max_forecast_age_minutes=args.max_forecast_age_minutes,
        )
        write_csv(samples, output_path)

        valid_hour_count = sum(1 for row in hourly.values() if row["valid"])
        model_b_count = sum(row["weather_available"] == 1 for row in samples)
        model_b_missing = len(samples) - model_b_count

        print()
        print("======================================")
        print(" EDGE AI DATASET COMPLETE")
        print("======================================")
        print(f"Hourly bins total : {len(hourly)}")
        print(f"Hourly bins valid : {valid_hour_count}")
        print(f"Model A samples   : {len(samples)}")
        print(f"Model B samples   : {model_b_count}")
        print(f"Weather missing   : {model_b_missing}")

        if samples:
            print(f"First issue time   : {samples[0]['issue_time_utc']}")
            print(f"Last issue time    : {samples[-1]['issue_time_utc']}")

        print(f"Output CSV         : {output_path}")
        print()
        print("Model A = sensor-only features.")
        print("Model B = same sensor features + historical Open-Meteo forecast known at prediction time.")
        print("Raw SQLite data was not modified.")

    finally:
        if conn is not None:
            conn.close()
        try:
            snapshot_path.unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == "__main__":
    main()
