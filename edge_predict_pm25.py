#!/usr/bin/env python3
import csv
import json
import math
import os
import sqlite3
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import joblib
import pandas as pd

from build_ml_dataset import (
    create_snapshot,
    load_hourly_sensor,
    load_weather_forecasts,
    select_forecast,
    mean,
)

BASE = Path(__file__).resolve().parent
DB_PATH = BASE / "environment.db"
RESULTS_DIR = BASE / "edge_ai_results"
MODEL_PATH = RESULTS_DIR / "RandomForest_B_edge.joblib"
BENCHMARK_PATH = RESULTS_DIR / "benchmark_metrics.csv"
OUTPUT_PATH = RESULTS_DIR / "latest_prediction.json"

MIN_TOTAL_ROWS = 480
MIN_VALID_RATIO = 0.90
MAX_FORECAST_AGE_MINUTES = 90

EXPECTED_FEATURES = [
    "pm25_current",
    "pm25_lag1",
    "pm25_lag2",
    "pm25_lag3",
    "pm25_mean_3h",
    "pm25_trend_3h",
    "pm10_current",
    "sensor_temperature",
    "sensor_humidity",
    "sensor_pressure",
    "sensor_light",
    "sensor_rain_fraction",
    "sensor_wifi_rssi",
    "hour_sin",
    "hour_cos",
    "dow_sin",
    "dow_cos",
    "forecast_temperature",
    "forecast_humidity",
    "forecast_pressure",
    "forecast_rain_probability",
    "forecast_precipitation",
    "forecast_cloud_cover",
    "forecast_wind_speed",
    "forecast_weather_code",
]


def floor_hour(dt):
    return dt.replace(
        minute=0,
        second=0,
        microsecond=0,
    )


def fmt_utc(dt):
    return dt.strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def build_live_feature_payload(
    hourly,
    forecast_index,
    now_utc,
):
    current_hour = floor_hour(
        now_utc
    )

    source_hour = (
        current_hour
        - timedelta(hours=1)
    )

    issue_time = current_hour
    target_hour = current_hour

    lag1_hour = (
        source_hour
        - timedelta(hours=1)
    )
    lag2_hour = (
        source_hour
        - timedelta(hours=2)
    )
    lag3_hour = (
        source_hour
        - timedelta(hours=3)
    )

    if source_hour not in hourly:
        return {
            "status": "unavailable",
            "reason": "latest_source_hour_missing",
            "issue_time": issue_time,
            "source_hour": source_hour,
        }

    source = hourly[
        source_hour
    ]

    if not source["valid"]:
        return {
            "status": "unavailable",
            "reason": "latest_source_hour_invalid",
            "issue_time": issue_time,
            "source_hour": source_hour,
        }

    lag_hours = [
        lag1_hour,
        lag2_hour,
        lag3_hour,
    ]

    if any(
        hour not in hourly
        for hour in lag_hours
    ):
        return {
            "status": "unavailable",
            "reason": "required_lag_hour_missing",
            "issue_time": issue_time,
            "source_hour": source_hour,
        }

    lag1 = hourly[
        lag1_hour
    ]
    lag2 = hourly[
        lag2_hour
    ]
    lag3 = hourly[
        lag3_hour
    ]

    if not all(
        item["valid"]
        for item in [
            lag1,
            lag2,
            lag3,
        ]
    ):
        return {
            "status": "unavailable",
            "reason": "lag_hour_invalid",
            "issue_time": issue_time,
            "source_hour": source_hour,
        }

    pm25_mean_3h = mean(
        [
            source["pm25"],
            lag1["pm25"],
            lag2["pm25"],
        ]
    )

    pm25_trend_3h = (
        float(source["pm25"])
        - float(lag2["pm25"])
    )

    hour_value = (
        issue_time.hour
    )
    dow_value = (
        issue_time.weekday()
    )

    hour_angle = (
        2.0
        * math.pi
        * hour_value
        / 24.0
    )

    dow_angle = (
        2.0
        * math.pi
        * dow_value
        / 7.0
    )

    forecast = select_forecast(
        forecast_index,
        issue_time,
        target_hour,
        MAX_FORECAST_AGE_MINUTES,
    )

    sensor_features = {
        "pm25_current":
            round(
                float(source["pm25"]),
                3,
            ),
        "pm25_lag1":
            round(
                float(lag1["pm25"]),
                3,
            ),
        "pm25_lag2":
            round(
                float(lag2["pm25"]),
                3,
            ),
        "pm25_lag3":
            round(
                float(lag3["pm25"]),
                3,
            ),
        "pm25_mean_3h":
            round(
                float(pm25_mean_3h),
                3,
            ),
        "pm25_trend_3h":
            round(
                pm25_trend_3h,
                3,
            ),
        "pm10_current":
            round(
                float(source["pm10"]),
                3,
            ),
        "sensor_temperature":
            source["temperature"],
        "sensor_humidity":
            source["humidity"],
        "sensor_pressure":
            source["pressure"],
        "sensor_light":
            source["light"],
        "sensor_rain_fraction":
            source["rain_fraction"],
        "sensor_wifi_rssi":
            source["wifi_rssi"],
        "hour_sin":
            round(
                math.sin(hour_angle),
                6,
            ),
        "hour_cos":
            round(
                math.cos(hour_angle),
                6,
            ),
        "dow_sin":
            round(
                math.sin(dow_angle),
                6,
            ),
        "dow_cos":
            round(
                math.cos(dow_angle),
                6,
            ),
    }

    if forecast is None:
        return {
            "status": "fallback",
            "reason": "weather_forecast_unavailable",
            "issue_time": issue_time,
            "source_hour": source_hour,
            "target_hour": target_hour,
            "features": sensor_features,
            "forecast": None,
            "source": source,
        }

    weather_features = {
        "forecast_temperature":
            forecast["temperature"],
        "forecast_humidity":
            forecast["humidity"],
        "forecast_pressure":
            forecast["surface_pressure"],
        "forecast_rain_probability":
            forecast["rain_probability"],
        "forecast_precipitation":
            forecast["precipitation"],
        "forecast_cloud_cover":
            forecast["cloud_cover"],
        "forecast_wind_speed":
            forecast["wind_speed"],
        "forecast_weather_code":
            forecast["weather_code"],
    }

    features = {
        **sensor_features,
        **weather_features,
    }

    if any(
        value is None
        for value
        in features.values()
    ):
        return {
            "status": "fallback",
            "reason": "feature_value_missing",
            "issue_time": issue_time,
            "source_hour": source_hour,
            "target_hour": target_hour,
            "features": features,
            "forecast": forecast,
            "source": source,
        }

    return {
        "status": "ok",
        "reason": None,
        "issue_time": issue_time,
        "source_hour": source_hour,
        "target_hour": target_hour,
        "features": features,
        "forecast": forecast,
        "source": source,
    }


def read_benchmark_metrics(
    path,
):
    if not path.exists():
        return None

    rows = {}

    with path.open(
        "r",
        encoding="utf-8",
        newline="",
    ) as file:
        for row in csv.DictReader(
            file
        ):
            name = row.get(
                "model"
            )

            if not name:
                continue

            rows[name] = {
                "mae":
                    float(
                        row["MAE"]
                    ),
                "rmse":
                    float(
                        row["RMSE"]
                    ),
                "r2":
                    float(
                        row["R2"]
                    ),
                "samples":
                    int(
                        float(
                            row["samples"]
                        )
                    ),
            }

    if not rows:
        return None

    return {
        "method":
            "chronological_80_20_holdout",

        "persistence":
            rows.get(
                "Persistence"
            ),

        "random_forest_a":
            rows.get(
                "RandomForest_A"
            ),

        "random_forest_b":
            rows.get(
                "RandomForest_B"
            ),
    }


def atomic_write_json(
    path,
    payload,
):
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    fd, tmp_name = tempfile.mkstemp(
        prefix=(
            path.name
            + "."
        ),
        suffix=".tmp",
        dir=path.parent,
    )

    os.close(
        fd
    )

    tmp_path = Path(
        tmp_name
    )

    try:
        tmp_path.write_text(
            json.dumps(
                payload,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        os.replace(
            tmp_path,
            path,
        )

    finally:
        tmp_path.unlink(
            missing_ok=True
        )


def main():
    started = time.perf_counter()

    generated_at = (
        datetime.now(
            timezone.utc
        )
        .replace(
            tzinfo=None
        )
    )

    if not DB_PATH.exists():
        raise FileNotFoundError(
            f"Database not found: {DB_PATH}"
        )

    if not MODEL_PATH.exists():
        raise FileNotFoundError(
            f"Edge model not found: {MODEL_PATH}. "
            "Run prepare_edge_model.py first."
        )

    snapshot_path = create_snapshot(
        DB_PATH
    )

    conn = None

    try:
        conn = sqlite3.connect(
            snapshot_path
        )

        hourly = load_hourly_sensor(
            conn,
            MIN_TOTAL_ROWS,
            MIN_VALID_RATIO,
        )

        forecast_index = (
            load_weather_forecasts(
                conn
            )
        )

        live = build_live_feature_payload(
            hourly,
            forecast_index,
            generated_at,
        )

    finally:
        if conn is not None:
            conn.close()

        snapshot_path.unlink(
            missing_ok=True
        )

    benchmark = read_benchmark_metrics(
        BENCHMARK_PATH
    )

    source = (
        live.get(
            "source"
        )
        or {}
    )

    persistence = source.get(
        "pm25"
    )

    target_hour = live.get(
        "target_hour",
        live["issue_time"],
    )

    result = {
        "status":
            live["status"],

        "generated_at_utc":
            fmt_utc(
                generated_at
            ),

        "edge_inference":
            True,

        "inference_location":
            "Raspberry Pi",

        "model":
            "RandomForest_B",

        "model_status":
            "experimental",

        "issue_time_utc":
            fmt_utc(
                live["issue_time"]
            ),

        "source_hour_start_utc":
            fmt_utc(
                live["source_hour"]
            ),

        "target_hour_start_utc":
            fmt_utc(
                target_hour
            ),

        "target_hour_end_utc":
            fmt_utc(
                target_hour
                + timedelta(hours=1)
            ),

        "source_qa": {
            "total_rows":
                source.get(
                    "total_rows"
                ),

            "valid_rows":
                source.get(
                    "valid_rows"
                ),

            "valid_ratio":
                source.get(
                    "valid_ratio"
                ),
        },

        "persistence_forecast_pm25":
            (
                float(
                    persistence
                )
                if persistence is not None
                else None
            ),

        "experimental_ml_forecast_pm25":
            None,

        "selected_method":
            "Persistence",

        "selected_forecast_pm25":
            (
                float(
                    persistence
                )
                if persistence is not None
                else None
            ),

        "fallback_reason":
            live.get(
                "reason"
            ),

        "weather":
            None,

        "benchmark":
            benchmark,

        "auto_training_enabled":
            False,
    }

    live_forecast = live.get(
        "forecast"
    )

    if live_forecast is not None:
        result["weather"] = {
            "available":
                True,

            "forecast_fetched_at_utc":
                fmt_utc(
                    live_forecast[
                        "fetched_at"
                    ]
                ),

            "forecast_age_minutes":
                round(
                    float(
                        live_forecast[
                            "age_minutes"
                        ]
                    ),
                    1,
                ),

            "forecast_lead_minutes":
                round(
                    float(
                        live_forecast[
                            "lead_minutes"
                        ]
                    ),
                    1,
                ),
        }

    else:
        result["weather"] = {
            "available":
                False,
        }

    if live["status"] == "ok":

        model = joblib.load(
            MODEL_PATH
        )

        model_features = list(
            model.feature_names_in_
        )

        if (
            model_features
            != EXPECTED_FEATURES
        ):
            raise RuntimeError(
                "Model feature schema mismatch. "
                "Refusing inference because live feature order "
                "does not match training."
            )

        frame = pd.DataFrame(
            [
                [
                    live["features"][
                        name
                    ]
                    for name
                    in model_features
                ]
            ],
            columns=model_features,
        )

        ml_prediction = max(
            0.0,
            float(
                model.predict(
                    frame
                )[0]
            ),
        )

        result[
            "experimental_ml_forecast_pm25"
        ] = ml_prediction

        result[
            "fallback_reason"
        ] = None

    result["runtime_ms"] = round(
        (
            time.perf_counter()
            - started
        )
        * 1000.0,
        1,
    )

    atomic_write_json(
        OUTPUT_PATH,
        result,
    )

    print(
        "======================================"
    )
    print(
        " AIRVIEW EDGE AI INFERENCE V1"
    )
    print(
        "======================================"
    )
    print(
        f"Status              : "
        f"{result['status']}"
    )
    print(
        f"Source hour         : "
        f"{result['source_hour_start_utc']}"
    )
    print(
        f"Target hour         : "
        f"{result['target_hour_start_utc']} -> "
        f"{result['target_hour_end_utc']}"
    )
    print(
        f"Persistence PM2.5   : "
        f"{result['persistence_forecast_pm25']}"
    )
    print(
        f"Experimental ML     : "
        f"{result['experimental_ml_forecast_pm25']}"
    )
    print(
        f"Selected method     : "
        f"{result['selected_method']}"
    )
    print(
        f"Weather available   : "
        f"{result['weather']['available']}"
    )
    print(
        f"Runtime             : "
        f"{result['runtime_ms']} ms"
    )
    print(
        f"Output              : "
        f"{OUTPUT_PATH}"
    )


if __name__ == "__main__":
    main()
