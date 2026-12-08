#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import math
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

TARGET = "target_pm25_t1"

MODEL_A_FEATURES = [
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
]

MODEL_B_EXTRA_FEATURES = [
    "forecast_temperature",
    "forecast_humidity",
    "forecast_pressure",
    "forecast_rain_probability",
    "forecast_precipitation",
    "forecast_cloud_cover",
    "forecast_wind_speed",
    "forecast_weather_code",
]

MODEL_B_FEATURES = MODEL_A_FEATURES + MODEL_B_EXTRA_FEATURES

RF_KWARGS = {
    "n_estimators": 200,
    "max_depth": 8,
    "random_state": 42,
    "n_jobs": 1,
}


@dataclass(frozen=True)
class Fold:
    number: int
    start: pd.Timestamp
    end: pd.Timestamp


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_dataset(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    required = ["issue_time_utc", TARGET, "weather_available"] + MODEL_B_FEATURES
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError("Missing dataset columns: " + ", ".join(missing))

    df = df.copy()
    df["issue_time_utc"] = pd.to_datetime(df["issue_time_utc"], errors="coerce")
    df = df.sort_values("issue_time_utc", kind="stable").reset_index(drop=True)
    return df


def prepare_datasets(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    a = df.dropna(subset=["issue_time_utc", TARGET] + MODEL_A_FEATURES).copy()
    b = df[
        pd.to_numeric(df["weather_available"], errors="coerce").fillna(0).astype(int) == 1
    ].dropna(subset=["issue_time_utc", TARGET] + MODEL_B_FEATURES).copy()

    a = a.sort_values("issue_time_utc", kind="stable").reset_index(drop=True)
    b = b.sort_values("issue_time_utc", kind="stable").reset_index(drop=True)
    return a, b


def make_rf() -> RandomForestRegressor:
    return RandomForestRegressor(**RF_KWARGS)


def compute_metrics(actual, predicted) -> dict:
    y = np.asarray(actual, dtype=float)
    p = np.asarray(predicted, dtype=float)
    if len(y) == 0:
        return {"samples": 0, "mae": None, "rmse": None, "r2": None}
    r2 = None if len(y) < 2 else float(r2_score(y, p))
    return {
        "samples": int(len(y)),
        "mae": float(mean_absolute_error(y, p)),
        "rmse": float(math.sqrt(mean_squared_error(y, p))),
        "r2": r2,
    }


def iter_time_folds(
    model_b_df: pd.DataFrame,
    initial_train_days: int = 14,
    test_hours: int = 24,
):
    if model_b_df.empty:
        return

    first = model_b_df["issue_time_utc"].min()
    last = model_b_df["issue_time_utc"].max()
    start = first + pd.Timedelta(days=initial_train_days)
    fold_no = 1

    while start <= last:
        end = start + pd.Timedelta(hours=test_hours)
        test = model_b_df[
            (model_b_df["issue_time_utc"] >= start)
            & (model_b_df["issue_time_utc"] < end)
        ]
        if not test.empty:
            yield Fold(fold_no, start, end)
            fold_no += 1
        start = end


def _metric_rows(scope: str, actual, preds: dict[str, np.ndarray]) -> list[dict]:
    rows = []
    for model, values in preds.items():
        m = compute_metrics(actual, values)
        rows.append({"scope": scope, "model": model, **m})
    return rows


def _metric_map(rows: list[dict], scope: str) -> dict:
    return {r["model"]: r for r in rows if r["scope"] == scope}


def _safe_iso(value) -> str | None:
    if value is None or pd.isna(value):
        return None
    return pd.Timestamp(value).strftime("%Y-%m-%d %H:%M:%S")


def evaluate_frozen_deployed(
    model_b: pd.DataFrame,
    model_path: Path,
    metadata_path: Path,
):
    if not model_path.exists() or not metadata_path.exists():
        return None, None

    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        cutoff = pd.to_datetime(metadata.get("dataset_last_issue_utc"), errors="coerce")
        model = joblib.load(model_path)
    except Exception as exc:
        return None, {"status": "unavailable", "reason": f"{type(exc).__name__}: {exc}"}

    if pd.isna(cutoff):
        return None, {"status": "unavailable", "reason": "missing deployed training cutoff"}

    rows = model_b[model_b["issue_time_utc"] > cutoff].copy()
    if rows.empty:
        return None, {
            "status": "unavailable",
            "reason": "no post-training rows",
            "training_cutoff_utc": _safe_iso(cutoff),
        }

    feature_names = list(getattr(model, "feature_names_in_", []))
    if feature_names and feature_names != MODEL_B_FEATURES:
        return None, {
            "status": "unavailable",
            "reason": "deployed model feature contract differs",
            "training_cutoff_utc": _safe_iso(cutoff),
        }

    pred = model.predict(rows[MODEL_B_FEATURES])
    result = compute_metrics(rows[TARGET], pred)
    summary = {
        "status": "ok",
        "training_cutoff_utc": _safe_iso(cutoff),
        "first_test_issue_utc": _safe_iso(rows["issue_time_utc"].min()),
        "last_test_issue_utc": _safe_iso(rows["issue_time_utc"].max()),
        **result,
    }
    details = pd.DataFrame(
        {
            "issue_time_utc": rows["issue_time_utc"],
            "actual_pm25": rows[TARGET].astype(float),
            "frozen_deployed_rf_b": pred,
        }
    )
    details["abs_error_frozen_deployed_rf_b"] = (
        details["actual_pm25"] - details["frozen_deployed_rf_b"]
    ).abs()
    return details, summary


def run_walk_forward(
    df: pd.DataFrame,
    initial_train_days: int,
    test_hours: int,
    min_train_a: int,
    min_train_b: int,
    high_pm_threshold: float,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    model_a, model_b = prepare_datasets(df)

    predictions = []
    fold_metrics = []

    for fold in iter_time_folds(model_b, initial_train_days, test_hours):
        train_a = model_a[model_a["issue_time_utc"] < fold.start]
        train_b = model_b[model_b["issue_time_utc"] < fold.start]
        test_b = model_b[
            (model_b["issue_time_utc"] >= fold.start)
            & (model_b["issue_time_utc"] < fold.end)
        ]

        if len(train_a) < min_train_a or len(train_b) < min_train_b or test_b.empty:
            continue

        rf_a = make_rf()
        rf_b = make_rf()
        rf_a.fit(train_a[MODEL_A_FEATURES], train_a[TARGET])
        rf_b.fit(train_b[MODEL_B_FEATURES], train_b[TARGET])

        actual = test_b[TARGET].to_numpy(float)
        persistence = test_b["pm25_current"].to_numpy(float)
        pred_a = rf_a.predict(test_b[MODEL_A_FEATURES])
        pred_b = rf_b.predict(test_b[MODEL_B_FEATURES])

        fold_preds = {
            "Persistence": persistence,
            "RandomForest_A": pred_a,
            "RandomForest_B": pred_b,
        }

        for row in _metric_rows("all", actual, fold_preds):
            fold_metrics.append(
                {
                    "fold": fold.number,
                    "test_start_utc": _safe_iso(fold.start),
                    "test_end_utc": _safe_iso(fold.end),
                    "train_a_samples": int(len(train_a)),
                    "train_b_samples": int(len(train_b)),
                    "test_samples": int(len(test_b)),
                    **row,
                }
            )

        high_mask = actual >= high_pm_threshold
        if high_mask.any():
            high_preds = {k: v[high_mask] for k, v in fold_preds.items()}
            for row in _metric_rows("high_pm25", actual[high_mask], high_preds):
                fold_metrics.append(
                    {
                        "fold": fold.number,
                        "test_start_utc": _safe_iso(fold.start),
                        "test_end_utc": _safe_iso(fold.end),
                        "train_a_samples": int(len(train_a)),
                        "train_b_samples": int(len(train_b)),
                        "test_samples": int(high_mask.sum()),
                        **row,
                    }
                )

        for i, (_, source_row) in enumerate(test_b.iterrows()):
            actual_i = float(actual[i])
            predictions.append(
                {
                    "fold": fold.number,
                    "issue_time_utc": _safe_iso(source_row["issue_time_utc"]),
                    "actual_pm25": actual_i,
                    "persistence": float(persistence[i]),
                    "random_forest_a": float(pred_a[i]),
                    "random_forest_b": float(pred_b[i]),
                    "abs_error_persistence": abs(actual_i - float(persistence[i])),
                    "abs_error_random_forest_a": abs(actual_i - float(pred_a[i])),
                    "abs_error_random_forest_b": abs(actual_i - float(pred_b[i])),
                    "high_pm25": bool(actual_i >= high_pm_threshold),
                }
            )

    pred_df = pd.DataFrame(predictions)
    fold_df = pd.DataFrame(fold_metrics)

    if pred_df.empty:
        raise RuntimeError(
            "No walk-forward folds were evaluated. "
            "Reduce initial train/min train requirements or check dataset coverage."
        )

    overall_rows = []
    actual = pred_df["actual_pm25"].to_numpy(float)
    all_preds = {
        "Persistence": pred_df["persistence"].to_numpy(float),
        "RandomForest_A": pred_df["random_forest_a"].to_numpy(float),
        "RandomForest_B": pred_df["random_forest_b"].to_numpy(float),
    }
    overall_rows.extend(_metric_rows("all", actual, all_preds))

    high = pred_df["high_pm25"].astype(bool).to_numpy()
    if high.any():
        overall_rows.extend(
            _metric_rows(
                f"high_pm25_ge_{high_pm_threshold:g}",
                actual[high],
                {k: v[high] for k, v in all_preds.items()},
            )
        )

    overall_df = pd.DataFrame(overall_rows)
    return overall_df, fold_df, pred_df


def main():
    ap = argparse.ArgumentParser(
        description="Leakage-safe expanding-window walk-forward validation for AirView PM2.5 +1h."
    )
    ap.add_argument("--csv", type=Path, default=Path("ml_pm25_hourly.csv"))
    ap.add_argument("--out-dir", type=Path, default=Path("edge_ai_results/walk_forward"))
    ap.add_argument("--initial-train-days", type=int, default=14)
    ap.add_argument("--test-hours", type=int, default=24)
    ap.add_argument("--min-train-a", type=int, default=250)
    ap.add_argument("--min-train-b", type=int, default=220)
    ap.add_argument("--high-pm-threshold", type=float, default=100.0)
    ap.add_argument(
        "--deployed-model",
        type=Path,
        default=Path("edge_ai_results/RandomForest_B_edge.joblib"),
    )
    ap.add_argument(
        "--deployed-metadata",
        type=Path,
        default=Path("edge_ai_results/edge_model_metadata.json"),
    )
    args = ap.parse_args()

    if not args.csv.exists():
        raise SystemExit(f"Dataset not found: {args.csv}")

    df = load_dataset(args.csv)
    model_a, model_b = prepare_datasets(df)

    overall, folds, predictions = run_walk_forward(
        df,
        initial_train_days=args.initial_train_days,
        test_hours=args.test_hours,
        min_train_a=args.min_train_a,
        min_train_b=args.min_train_b,
        high_pm_threshold=args.high_pm_threshold,
    )

    frozen_details, frozen_summary = evaluate_frozen_deployed(
        model_b, args.deployed_model, args.deployed_metadata
    )

    args.out_dir.mkdir(parents=True, exist_ok=True)
    overall_path = args.out_dir / "walk_forward_metrics.csv"
    folds_path = args.out_dir / "walk_forward_folds.csv"
    predictions_path = args.out_dir / "walk_forward_predictions.csv"
    summary_path = args.out_dir / "walk_forward_summary.json"

    overall.to_csv(overall_path, index=False)
    folds.to_csv(folds_path, index=False)
    predictions.to_csv(predictions_path, index=False)

    if frozen_details is not None:
        frozen_details.to_csv(args.out_dir / "frozen_deployed_post_train_predictions.csv", index=False)

    all_scope = overall[overall["scope"] == "all"].sort_values("mae")
    best = all_scope.iloc[0].to_dict()

    summary = {
        "schema_version": 1,
        "method": "expanding_window_time_blocks",
        "dataset": {
            "path": str(args.csv),
            "sha256": sha256_file(args.csv),
            "model_a_samples": int(len(model_a)),
            "model_b_samples": int(len(model_b)),
            "first_issue_utc": _safe_iso(df["issue_time_utc"].min()),
            "last_issue_utc": _safe_iso(df["issue_time_utc"].max()),
        },
        "validation": {
            "initial_train_days": args.initial_train_days,
            "test_hours": args.test_hours,
            "min_train_a": args.min_train_a,
            "min_train_b": args.min_train_b,
            "folds_evaluated": int(predictions["fold"].nunique()),
            "test_rows_total": int(len(predictions)),
            "common_test_requirement": "weather_available=1 so Persistence, RF A and RF B share identical test timestamps",
            "model_a_training": "all valid Model A rows strictly before each fold",
            "model_b_training": "all valid Model B rows strictly before each fold",
        },
        "high_pm25_threshold": args.high_pm_threshold,
        "overall_metrics": overall.to_dict(orient="records"),
        "best_by_overall_mae": {
            "model": best["model"],
            "mae": best["mae"],
        },
        "frozen_deployed_rf_b_post_training": frozen_summary,
        "promotion": {
            "automatic": False,
            "note": "This script never replaces the deployed Edge model.",
        },
    }
    summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    print("=" * 72)
    print("AIRVIEW WALK-FORWARD VALIDATION COMPLETE")
    print("=" * 72)
    print(f"Dataset A samples : {len(model_a)}")
    print(f"Dataset B samples : {len(model_b)}")
    print(f"Folds evaluated   : {predictions['fold'].nunique()}")
    print(f"Common test rows  : {len(predictions)}")
    print()
    print("OVERALL — COMMON TEST TIMESTAMPS")
    print(all_scope[["model", "mae", "rmse", "r2", "samples"]].to_string(index=False))
    print()

    high_scope_name = f"high_pm25_ge_{args.high_pm_threshold:g}"
    high_scope = overall[overall["scope"] == high_scope_name].sort_values("mae")
    if not high_scope.empty:
        print(f"HIGH PM2.5 — target >= {args.high_pm_threshold:g} µg/m³")
        print(high_scope[["model", "mae", "rmse", "r2", "samples"]].to_string(index=False))
        print()

    if frozen_summary:
        print("FROZEN DEPLOYED RF B — POST-TRAINING PERIOD")
        print(json.dumps(frozen_summary, indent=2, ensure_ascii=False))
        print()

    print(f"Best overall MAE  : {best['model']} ({best['mae']:.3f})")
    print("Auto promotion    : NO")
    print()
    print("Saved:")
    print(overall_path)
    print(folds_path)
    print(predictions_path)
    print(summary_path)


if __name__ == "__main__":
    main()
