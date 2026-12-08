#!/usr/bin/env python3
import argparse, math
from pathlib import Path
import pandas as pd
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

TARGET="target_pm25_t1"
FEATURES=["pm25_current","pm25_lag1","pm25_lag2","pm25_lag3","pm25_mean_3h","pm25_trend_3h","pm10_current","sensor_temperature","sensor_humidity","sensor_pressure","sensor_light","sensor_rain_fraction","sensor_wifi_rssi","hour_sin","hour_cos","dow_sin","dow_cos"]
TIME_CANDS=["issue_time_utc","target_hour_start_utc","target_time_utc","issue_time"]

def metrics(d):
    y=d[TARGET].astype(float); p=d["pm25_current"].astype(float)
    return len(d), mean_absolute_error(y,p), math.sqrt(mean_squared_error(y,p)), r2_score(y,p)

ap=argparse.ArgumentParser()
ap.add_argument("--csv",default="ml_pm25_hourly.csv")
ap.add_argument("--previous-a-samples",type=int,default=462)
ap.add_argument("--out-dir",default="edge_ai_results/benchmark_diagnostics")
a=ap.parse_args()

df=pd.read_csv(a.csv)
tc=next((c for c in TIME_CANDS if c in df.columns),None)
if not tc: raise SystemExit("Không tìm thấy cột thời gian.")
missing=[c for c in FEATURES+[TARGET] if c not in df.columns]
if missing: raise SystemExit("Thiếu cột: "+", ".join(missing))
df[tc]=pd.to_datetime(df[tc],errors="coerce")
df=df.sort_values(tc).reset_index(drop=True)
A=df.dropna(subset=FEATURES+[TARGET,tc]).copy()

test_n=math.ceil(len(A)*0.2)
train=A.iloc[:-test_n].copy(); test=A.iloc[-test_n:].copy()
n,mae,rmse,r2=metrics(test)

print("="*60)
print("AIRVIEW PM2.5 BENCHMARK SHIFT DIAGNOSTIC")
print("="*60)
print(f"Model A usable : {len(A)}")
print(f"Current split  : train={len(train)}, test={len(test)}")
print(f"Current period : {test[tc].iloc[0]} -> {test[tc].iloc[-1]}")
print(f"Persistence    : MAE={mae:.6f} RMSE={rmse:.6f} R2={r2:.6f}")

old_test=None
if 1 < a.previous_a_samples <= len(A):
    old=A.iloc[:a.previous_a_samples].copy()
    old_n=math.ceil(len(old)*0.2)
    old_test=old.iloc[-old_n:].copy()
    n0,mae0,rmse0,r20=metrics(old_test)
    print("\nSIMULATED OLD SNAPSHOT")
    print(f"Model A samples: {len(old)}")
    print(f"Old split      : train={len(old)-old_n}, test={old_n}")
    print(f"Old period     : {old_test[tc].iloc[0]} -> {old_test[tc].iloc[-1]}")
    print(f"Persistence    : MAE={mae0:.6f} RMSE={rmse0:.6f} R2={r20:.6f}")

def stats(name,d):
    s=d[TARGET].astype(float)
    print(f"\n{name}")
    print(f"n={len(s)} mean={s.mean():.2f} median={s.median():.2f} std={s.std():.2f}")
    print(f"min={s.min():.2f} p90={s.quantile(.9):.2f} p95={s.quantile(.95):.2f} max={s.max():.2f}")

stats("TRAIN TARGET",train)
stats("CURRENT TEST TARGET",test)
if old_test is not None: stats("OLD TEST TARGET",old_test)

e=test[[tc,"pm25_current",TARGET]].copy()
e["signed_change"]=e[TARGET]-e["pm25_current"]
e["abs_error"]=e["signed_change"].abs()
e["squared_error"]=e["signed_change"]**2
e["date"]=e[tc].dt.date

print("\nCURRENT TEST |ΔPM2.5|")
for th in [5,10,20,30,50]:
    k=int((e.abs_error>=th).sum())
    print(f">={th:2}: {k:3}/{len(e)} ({100*k/len(e):5.1f}%)")

tot_abs=e.abs_error.sum(); tot_sq=e.squared_error.sum()
s=e.sort_values("abs_error",ascending=False)
print("\nERROR CONCENTRATION")
for k in [1,3,5,10,20]:
    k=min(k,len(s))
    print(f"Top {k:2}: abs={100*s.head(k).abs_error.sum()/tot_abs:5.1f}% sq={100*s.head(k).squared_error.sum()/tot_sq:5.1f}%")

print("\nTOP 10 WORST HOURS")
for _,r in s.head(10).iterrows():
    print(f"{r[tc]} | prev={r.pm25_current:.2f} actual={r[TARGET]:.2f} error={r.abs_error:.2f}")

daily=e.groupby("date").agg(samples=("abs_error","size"),mae=("abs_error","mean"),mse=("squared_error","mean"),target_max=(TARGET,"max"),max_jump=("abs_error","max")).reset_index()
daily["rmse"]=daily["mse"].pow(.5)
print("\nDAILY PERSISTENCE ERROR")
for _,r in daily.iterrows():
    print(f"{r.date} | n={int(r.samples):2} MAE={r.mae:.2f} RMSE={r.rmse:.2f} target_max={r.target_max:.2f} max_jump={r.max_jump:.2f}")

out=Path(a.out_dir); out.mkdir(parents=True,exist_ok=True)
s.to_csv(out/"current_test_errors.csv",index=False)
s.head(30).to_csv(out/"worst_30_persistence_hours.csv",index=False)
daily.to_csv(out/"persistence_daily_error.csv",index=False)
print("\nSaved:")
print(out/"current_test_errors.csv")
print(out/"worst_30_persistence_hours.csv")
print(out/"persistence_daily_error.csv")
