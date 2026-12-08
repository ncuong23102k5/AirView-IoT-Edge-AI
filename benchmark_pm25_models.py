import pandas as pd
import numpy as np
from pathlib import Path
import json
import joblib

from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score


BASE = Path(__file__).resolve().parent
CSV = BASE / "ml_pm25_hourly.csv"
OUT = BASE / "edge_ai_results"
OUT.mkdir(exist_ok=True)


def rmse(y_true, y_pred):
    return float(np.sqrt(mean_squared_error(y_true, y_pred)))


print("[AI] Loading dataset")

df = pd.read_csv(CSV)
df["issue_time_utc"] = pd.to_datetime(df["issue_time_utc"])
df = df.sort_values("issue_time_utc").reset_index(drop=True)

target = "target_pm25_t1"

sensor_features = [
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

weather_features = [
    "forecast_temperature",
    "forecast_humidity",
    "forecast_pressure",
    "forecast_rain_probability",
    "forecast_precipitation",
    "forecast_cloud_cover",
    "forecast_wind_speed",
    "forecast_weather_code",
]

all_features = sensor_features + weather_features

# --------------------------------------------------
# Chronological 80/20 split
# --------------------------------------------------

split = int(len(df) * 0.8)

train = df.iloc[:split].copy()
test = df.iloc[split:].copy()

# --------------------------------------------------
# COMMON TEST SET
#
# All three methods are evaluated on exactly the same
# timestamps. Model B requires valid historical weather,
# therefore the comparison set is restricted to rows
# where all sensor + weather features and target exist.
# --------------------------------------------------

common_test = test.dropna(
    subset=all_features + [target]
).copy()

if "weather_available" in common_test.columns:
    common_test = common_test[
        common_test["weather_available"].eq(1)
    ].copy()

common_test = common_test.sort_values(
    "issue_time_utc"
).reset_index(drop=True)

if len(common_test) < 2:
    raise RuntimeError(
        "Not enough common test samples for benchmark."
    )

print(
    f"Chronological split: "
    f"train={len(train)}, raw_test={len(test)}"
)

print(
    f"Common test set: {len(common_test)} samples"
)

if len(common_test) != len(test):
    print(
        f"Excluded from common test: "
        f"{len(test) - len(common_test)} sample(s)"
    )

results = []

# --------------------------------------------------
# Persistence
# --------------------------------------------------

y_true = common_test[target]
y_pred = common_test["pm25_current"]

results.append({
    "model": "Persistence",
    "MAE": float(mean_absolute_error(y_true, y_pred)),
    "RMSE": rmse(y_true, y_pred),
    "R2": float(r2_score(y_true, y_pred)),
    "samples": int(len(common_test)),
})

# --------------------------------------------------
# Random Forest
#
# Training sets may differ because RF B requires
# historical weather. Evaluation set is identical.
# --------------------------------------------------

def train_rf(name, features):
    train_data = train.dropna(
        subset=features + [target]
    ).copy()

    if name == "RandomForest_B" and "weather_available" in train_data.columns:
        train_data = train_data[
            train_data["weather_available"].eq(1)
        ].copy()

    test_data = common_test

    print(
        f"{name}: "
        f"train={len(train_data)}, "
        f"test={len(test_data)}"
    )

    model = RandomForestRegressor(
        n_estimators=200,
        max_depth=8,
        random_state=42,
        n_jobs=1,
    )

    model.fit(
        train_data[features],
        train_data[target],
    )

    pred = model.predict(
        test_data[features]
    )

    results.append({
        "model": name,
        "MAE": float(
            mean_absolute_error(
                test_data[target],
                pred,
            )
        ),
        "RMSE": rmse(
            test_data[target],
            pred,
        ),
        "R2": float(
            r2_score(
                test_data[target],
                pred,
            )
        ),
        "samples": int(len(test_data)),
    })

    joblib.dump(
        model,
        OUT / f"{name}.joblib",
    )

    pd.DataFrame({
        "time": test_data["issue_time_utc"],
        "actual": test_data[target],
        "prediction": pred,
    }).to_csv(
        OUT / f"{name}_prediction.csv",
        index=False,
    )


train_rf(
    "RandomForest_A",
    sensor_features,
)

train_rf(
    "RandomForest_B",
    sensor_features + weather_features,
)

# --------------------------------------------------
# Save benchmark
# --------------------------------------------------

result_df = pd.DataFrame(results)

# Safety check: all models MUST have identical test size.
if result_df["samples"].nunique() != 1:
    raise RuntimeError(
        "Benchmark error: models were not evaluated "
        "on the same test sample count."
    )

result_df.to_csv(
    OUT / "benchmark_metrics.csv",
    index=False,
)

with open(
    OUT / "benchmark_summary.json",
    "w",
    encoding="utf-8",
) as f:
    json.dump(
        results,
        f,
        indent=2,
    )

print("==============================")
print("EDGE AI BENCHMARK COMPLETE")
print("==============================")
print(result_df.to_string(index=False))
