#!/usr/bin/env python3
import csv
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import joblib
import pandas as pd
from sklearn.ensemble import RandomForestRegressor

BASE = Path(__file__).resolve().parent
CSV_PATH = BASE / "ml_pm25_hourly.csv"
RESULTS_DIR = BASE / "edge_ai_results"
MODEL_PATH = RESULTS_DIR / "RandomForest_B_edge.joblib"
META_PATH = RESULTS_DIR / "edge_model_metadata.json"
BENCHMARK_PATH = RESULTS_DIR / "benchmark_metrics.csv"
TARGET = "target_pm25_t1"

FEATURE_COLUMNS = [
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


def prepare_training_frame(df):
    required = FEATURE_COLUMNS + [TARGET, "weather_available", "issue_time_utc"]
    missing = [name for name in required if name not in df.columns]
    if missing:
        raise RuntimeError(f"Dataset missing required columns: {missing}")

    usable = df[df["weather_available"] == 1].copy()
    usable = usable.dropna(subset=FEATURE_COLUMNS + [TARGET])
    usable["issue_time_utc"] = pd.to_datetime(usable["issue_time_utc"])
    usable = usable.sort_values("issue_time_utc")
    return usable


def read_benchmark(path):
    if not path.exists():
        return None

    rows = {}
    with path.open("r", encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            name = row.get("model")
            if not name:
                continue
            rows[name] = {
                "mae": float(row["MAE"]),
                "rmse": float(row["RMSE"]),
                "r2": float(row["R2"]),
                "samples": int(float(row["samples"])),
            }

    if not rows:
        return None

    return {
        "method": "chronological_80_20_holdout",
        "persistence": rows.get("Persistence"),
        "random_forest_a": rows.get("RandomForest_A"),
        "random_forest_b": rows.get("RandomForest_B"),
    }


def atomic_joblib_dump(obj, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".",
        suffix=".tmp",
        dir=path.parent,
    )
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        joblib.dump(obj, tmp_path)
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def atomic_json_dump(payload, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".",
        suffix=".tmp",
        dir=path.parent,
    )
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def main():
    if not CSV_PATH.exists():
        raise FileNotFoundError(f"Dataset not found: {CSV_PATH}")

    df = pd.read_csv(CSV_PATH)
    usable = prepare_training_frame(df)

    if len(usable) < 100:
        raise RuntimeError(
            f"Only {len(usable)} usable Model B samples; refusing to train edge model."
        )

    model = RandomForestRegressor(
        n_estimators=200,
        max_depth=8,
        random_state=42,
        n_jobs=1,
    )

    model.fit(
        usable[FEATURE_COLUMNS],
        usable[TARGET],
    )

    atomic_joblib_dump(
        model,
        MODEL_PATH,
    )

    benchmark = read_benchmark(
        BENCHMARK_PATH
    )

    meta = {
        "schema_version": 1,
        "model_name": "RandomForest_B",
        "model_status": "experimental",
        "trained_at_utc": datetime.now(timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        "training_samples": int(len(usable)),
        "dataset_first_issue_utc": usable["issue_time_utc"].iloc[0].strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        "dataset_last_issue_utc": usable["issue_time_utc"].iloc[-1].strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        "target": TARGET,
        "target_description": (
            "PM2.5 hourly mean for the target hour, one hourly step ahead "
            "from the completed source hour"
        ),
        "features": FEATURE_COLUMNS,
        "hyperparameters": {
            "n_estimators": 200,
            "max_depth": 8,
            "random_state": 42,
            "n_jobs": 1,
        },
        "benchmark": benchmark,
        "deployment_note": (
            "Experimental Edge model retrained on all currently usable Model B "
            "rows after benchmark evaluation. Persistence remains the operational "
            "baseline until stronger validation supports promotion."
        ),
    }

    atomic_json_dump(
        meta,
        META_PATH,
    )

    print("======================================")
    print(" AIRVIEW EXPERIMENTAL EDGE MODEL")
    print("======================================")
    print(f"Training samples    : {len(usable)}")
    print(f"Dataset first issue : {meta['dataset_first_issue_utc']}")
    print(f"Dataset last issue  : {meta['dataset_last_issue_utc']}")
    print(f"Features            : {len(FEATURE_COLUMNS)}")
    print(f"Model               : {MODEL_PATH}")
    print(f"Metadata            : {META_PATH}")
    print("Status              : EXPERIMENTAL")


if __name__ == "__main__":
    main()
