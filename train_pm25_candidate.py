#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import joblib
import pandas as pd

from walk_forward_validate_pm25 import (
    MODEL_B_FEATURES,
    RF_KWARGS,
    TARGET,
    load_dataset,
    make_rf,
    prepare_datasets,
    sha256_file,
)


def assert_safe_output_path(candidate_path: Path, deployed_path: Path) -> None:
    if candidate_path.resolve() == deployed_path.resolve():
        raise ValueError("Candidate output path must not equal deployed model path.")


def build_metadata(
    model_b: pd.DataFrame,
    dataset_path: Path,
    dataset_sha256: str,
    validation_summary: dict | None,
) -> dict:
    return {
        "schema_version": 1,
        "model_name": "RandomForest_B",
        "model_status": "candidate_not_deployed",
        "trained_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "training_samples": int(len(model_b)),
        "dataset_path": str(dataset_path),
        "dataset_sha256": dataset_sha256,
        "dataset_first_issue_utc": pd.Timestamp(model_b["issue_time_utc"].min()).strftime("%Y-%m-%d %H:%M:%S"),
        "dataset_last_issue_utc": pd.Timestamp(model_b["issue_time_utc"].max()).strftime("%Y-%m-%d %H:%M:%S"),
        "target": TARGET,
        "features": MODEL_B_FEATURES,
        "hyperparameters": RF_KWARGS,
        "validation_summary": validation_summary,
        "deployment": {
            "automatically_promoted": False,
            "deployed_model_unchanged": True,
            "note": "Candidate only. Promotion requires manual review and a separate deployment step.",
        },
    }


def atomic_joblib_dump(model, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        joblib.dump(model, tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def atomic_json_dump(data: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def main():
    ap = argparse.ArgumentParser(description="Train a non-deployed AirView RF-B candidate model.")
    ap.add_argument("--csv", type=Path, default=Path("ml_pm25_hourly.csv"))
    ap.add_argument(
        "--candidate-model",
        type=Path,
        default=Path("edge_ai_results/candidates/RandomForest_B_candidate.joblib"),
    )
    ap.add_argument(
        "--candidate-metadata",
        type=Path,
        default=Path("edge_ai_results/candidates/candidate_metadata.json"),
    )
    ap.add_argument(
        "--deployed-model",
        type=Path,
        default=Path("edge_ai_results/RandomForest_B_edge.joblib"),
    )
    ap.add_argument(
        "--validation-summary",
        type=Path,
        default=Path("edge_ai_results/walk_forward/walk_forward_summary.json"),
    )
    args = ap.parse_args()

    assert_safe_output_path(args.candidate_model, args.deployed_model)

    if not args.csv.exists():
        raise SystemExit(f"Dataset not found: {args.csv}")

    deployed_before = None
    if args.deployed_model.exists():
        deployed_before = sha256_file(args.deployed_model)

    df = load_dataset(args.csv)
    _, model_b = prepare_datasets(df)
    if model_b.empty:
        raise SystemExit("No usable Model B rows.")

    validation = None
    if args.validation_summary.exists():
        validation = json.loads(args.validation_summary.read_text(encoding="utf-8"))

    model = make_rf()
    model.fit(model_b[MODEL_B_FEATURES], model_b[TARGET])

    atomic_joblib_dump(model, args.candidate_model)

    metadata = build_metadata(
        model_b,
        dataset_path=args.csv,
        dataset_sha256=sha256_file(args.csv),
        validation_summary=validation,
    )
    atomic_json_dump(metadata, args.candidate_metadata)

    if deployed_before is not None:
        deployed_after = sha256_file(args.deployed_model)
        if deployed_after != deployed_before:
            raise RuntimeError("Safety check failed: deployed model changed during candidate training.")

    print("=" * 64)
    print("AIRVIEW RF-B CANDIDATE TRAINING COMPLETE")
    print("=" * 64)
    print(f"Training samples   : {len(model_b)}")
    print(f"First issue        : {metadata['dataset_first_issue_utc']}")
    print(f"Last issue         : {metadata['dataset_last_issue_utc']}")
    print(f"Features           : {len(MODEL_B_FEATURES)}")
    print(f"Candidate model    : {args.candidate_model}")
    print(f"Candidate metadata : {args.candidate_metadata}")
    print("Deployed model     : UNCHANGED")
    print("Status             : candidate_not_deployed")


if __name__ == "__main__":
    main()
