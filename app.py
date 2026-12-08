import sqlite3
import json
import math
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from flask import Flask, render_template, jsonify, request

from aqi_service import calculate_dust_aqi


# ======================================================
# CONFIG
# ======================================================

BASE_DIR = Path(__file__).resolve().parent

DB_PATH = BASE_DIR / "environment.db"

VN_TIMEZONE = ZoneInfo("Asia/Ho_Chi_Minh")


# ======================================================
# FLASK APP
# ======================================================

app = Flask(__name__)


# ======================================================
# DATABASE
# ======================================================

@contextmanager
def get_db_connection():

    conn = None

    try:

        conn = sqlite3.connect(
            DB_PATH,
            timeout=10.0
        )

        conn.row_factory = sqlite3.Row

        conn.execute(
            "PRAGMA busy_timeout = 10000"
        )

        yield conn

    finally:

        if conn is not None:
            conn.close()


# ======================================================
# TIME CONVERSION
# ======================================================

def utc_to_vietnam(timestamp_text):
    """
    Convert SQLite UTC timestamp:

        2026-09-15 13:20:08

    To Vietnam local time:

        2026-09-15 20:20:08
    """

    if not timestamp_text:
        return None

    try:

        dt_utc = datetime.strptime(
            timestamp_text,
            "%Y-%m-%d %H:%M:%S"
        )

        dt_utc = dt_utc.replace(
            tzinfo=timezone.utc
        )

        dt_vn = dt_utc.astimezone(
            VN_TIMEZONE
        )

        return dt_vn.strftime(
            "%Y-%m-%d %H:%M:%S"
        )

    except ValueError:

        return timestamp_text


# ======================================================
# LATEST SENSOR
# ======================================================

def get_latest_sensor():

    with get_db_connection() as conn:

        row = conn.execute(
            """
            SELECT *
            FROM sensor_data
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()

    if row is None:
        return None

    sensor = dict(row)

    sensor["timestamp_vn"] = utc_to_vietnam(
        sensor.get("timestamp_utc")
    )

    return sensor


# ======================================================
# LATEST WEATHER
# ======================================================

def get_latest_weather():

    with get_db_connection() as conn:

        row = conn.execute(
            """
            SELECT *
            FROM weather_current
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()

    if row is None:
        return None

    weather = dict(row)

    weather["fetched_at_vn"] = utc_to_vietnam(
        weather.get("fetched_at_utc")
    )

    return weather


# ======================================================
# WEATHER FORECAST
# ======================================================

def get_weather_forecast(limit=6):
    """
    Lay 6 forecast records moi nhat.

    Sau do reverse de hien thi
    theo thu tu thoi gian tang dan.
    """

    with get_db_connection() as conn:

        rows = conn.execute(
            """
            SELECT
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

            ORDER BY id DESC

            LIMIT ?
            """,
            (limit,)
        ).fetchall()

    rows = list(
        reversed(rows)
    )

    return [
        dict(row)
        for row in rows
    ]


# ======================================================
# HISTORY DOWNSAMPLING CONFIG
# ======================================================

def get_bucket_seconds(hours):
    """
    Dashboard only.

    Raw SQLite data is NOT changed.

    1 hour:
        average every 1 minute

    6 hours:
        average every 5 minutes

    24 hours:
        average every 15 minutes
    """

    if hours == 1:
        return 60

    if hours == 6:
        return 5 * 60

    if hours == 24:
        return 15 * 60

    return 60


# ======================================================
# HISTORY DATA
# ======================================================

def get_history(hours=1):

    allowed_hours = [
        1,
        6,
        24
    ]

    if hours not in allowed_hours:
        hours = 1

    bucket_seconds = get_bucket_seconds(
        hours
    )

    with get_db_connection() as conn:

        # --------------------------------------------------
        # Raw record count
        # --------------------------------------------------

        raw_count = conn.execute(
            """
            SELECT COUNT(*)

            FROM sensor_data

            WHERE datetime(timestamp_utc)
                  >= datetime('now', ?)
            """,
            (
                f"-{hours} hours",
            )
        ).fetchone()[0]

        # --------------------------------------------------
        # Downsample for dashboard
        # --------------------------------------------------

        rows = conn.execute(
            """
            WITH filtered AS (

                SELECT

                    CAST(
                        strftime(
                            '%s',
                            timestamp_utc
                        )
                        AS INTEGER
                    ) AS ts,

                    temperature,
                    humidity,
                    pressure,
                    pm25

                FROM sensor_data

                WHERE datetime(timestamp_utc)
                      >= datetime('now', ?)
            ),

            bucketed AS (

                SELECT

                    (ts / ?) * ?
                    AS bucket_epoch,

                    AVG(
                        temperature
                    ) AS temperature,

                    AVG(
                        humidity
                    ) AS humidity,

                    AVG(
                        pressure
                    ) AS pressure,

                    -- AVG ignores SQL NULL values.
                    --
                    -- If an entire bucket has
                    -- no valid PM2.5 data,
                    -- the result remains NULL.

                    AVG(
                        pm25
                    ) AS pm25

                FROM filtered

                GROUP BY bucket_epoch
            )

            SELECT

                datetime(
                    bucket_epoch,
                    'unixepoch'
                ) AS timestamp_utc,

                temperature,
                humidity,
                pressure,
                pm25

            FROM bucketed

            ORDER BY bucket_epoch ASC
            """,
            (
                f"-{hours} hours",
                bucket_seconds,
                bucket_seconds
            )
        ).fetchall()

    # ==================================================
    # PREPARE API DATA
    # ==================================================

    timestamps = []

    temperature = []

    humidity = []

    pressure = []

    pm25 = []

    for row in rows:

        # --------------------------------------------------
        # Timestamp UTC -> Vietnam time
        # --------------------------------------------------

        try:

            dt_utc = datetime.strptime(
                row["timestamp_utc"],
                "%Y-%m-%d %H:%M:%S"
            )

            dt_utc = dt_utc.replace(
                tzinfo=timezone.utc
            )

            dt_vn = dt_utc.astimezone(
                VN_TIMEZONE
            )

            if hours == 24:

                time_label = dt_vn.strftime(
                    "%d/%m %H:%M"
                )

            else:

                time_label = dt_vn.strftime(
                    "%H:%M"
                )

        except (
            ValueError,
            TypeError
        ):

            time_label = row[
                "timestamp_utc"
            ]

        timestamps.append(
            time_label
        )

        # --------------------------------------------------
        # Temperature
        # --------------------------------------------------

        if row["temperature"] is not None:

            temperature.append(
                round(
                    row["temperature"],
                    2
                )
            )

        else:

            temperature.append(
                None
            )

        # --------------------------------------------------
        # Humidity
        # --------------------------------------------------

        if row["humidity"] is not None:

            humidity.append(
                round(
                    row["humidity"],
                    2
                )
            )

        else:

            humidity.append(
                None
            )

        # --------------------------------------------------
        # Pressure
        # --------------------------------------------------

        if row["pressure"] is not None:

            pressure.append(
                round(
                    row["pressure"],
                    2
                )
            )

        else:

            pressure.append(
                None
            )

        # --------------------------------------------------
        # PM2.5
        # --------------------------------------------------

        # SQL NULL -> Python None
        #
        # Flask jsonify:
        # None -> JSON null
        #
        # Chart.js:
        # null -> missing point

        if row["pm25"] is not None:

            pm25.append(
                round(
                    row["pm25"],
                    1
                )
            )

        else:

            pm25.append(
                None
            )

    return {

        "hours":
            hours,

        "bucket_seconds":
            bucket_seconds,

        "raw_count":
            raw_count,

        "count":
            len(rows),

        "timestamps":
            timestamps,

        "temperature":
            temperature,

        "humidity":
            humidity,

        "pressure":
            pressure,

        "pm25":
            pm25
    }


# ======================================================
# HOME PAGE
# ======================================================

@app.route("/")
def index():

    sensor = get_latest_sensor()

    weather = get_latest_weather()

    forecast = get_weather_forecast(
        limit=6
    )

    return render_template(
        "index.html",

        sensor=sensor,

        weather=weather,

        forecast=forecast
    )


# ======================================================
# API - LATEST
# ======================================================

@app.route("/api/latest")
def latest_api():

    sensor = get_latest_sensor()

    weather = get_latest_weather()

    return jsonify(
        {
            "sensor":
                sensor,

            "weather":
                weather
        }
    )


# ======================================================
# API - HISTORY
# ======================================================

@app.route("/api/history")
def history_api():

    try:

        hours = int(
            request.args.get(
                "hours",
                1
            )
        )

    except (
        ValueError,
        TypeError
    ):

        hours = 1

    return jsonify(
        get_history(
            hours
        )
    )


# ======================================================
# API - DUST AQI
# ======================================================

@app.route("/api/aqi")
def aqi_api():
    """
    Dust AQI calculated from:

        PM2.5
        PM10

    Source:
        PMS7003

    Calculation is handled by:
        aqi_service.py
    """

    try:

        result = calculate_dust_aqi()

        return jsonify(
            result
        )

    except Exception as error:

        app.logger.exception(
            "AQI calculation failed"
        )

        return jsonify(
            {
                "status":
                    "error",

                "aqi":
                    None,

                "message":
                    str(error)
            }
        ), 500


# ======================================================
# API - HEALTH
# ======================================================

@app.route("/api/health")
def health_api():

    try:

        with get_db_connection() as conn:

            sensor_count = conn.execute(
                """
                SELECT COUNT(*)

                FROM sensor_data
                """
            ).fetchone()[0]

            weather_count = conn.execute(
                """
                SELECT COUNT(*)

                FROM weather_current
                """
            ).fetchone()[0]

        return jsonify(
            {
                "status":
                    "ok",

                "sensor_records":
                    sensor_count,

                "weather_records":
                    weather_count
            }
        )

    except sqlite3.Error as error:

        return jsonify(
            {
                "status":
                    "error",

                "message":
                    str(error)
            }
        ), 500


# ======================================================
# EDGE AI - EVALUATION STATUS ONLY
# ======================================================
# These limits describe this read-only panel, not live sensor/AQI quality.
EDGE_AI_REPORT_MAX_BYTES = 1024 * 1024
EDGE_AI_REPORT_WARNING_SECONDS = 24 * 60 * 60

app.config.setdefault(
    "EDGE_AI_REPORT_PATH",
    BASE_DIR / "data_quality_results" / "data_quality_summary.json",
)


def _edge_utc(value):
    """Parse the report's UTC timestamp; never substitute a current date."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Missing timestamp")
    value = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _edge_timestamp(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def _edge_reject_constant(value):
    raise ValueError("Non-finite JSON number")


def read_edge_ai_status(report_path: Path, now=None) -> dict:
    """Read a small report only. No SQLite, model loading, training or inference.

    Deployment fields describe this evaluation-only release, not an automatic
    discovery of installed models. Connect actual deployment metadata in a
    future inference release before changing them.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    result = {
        "schema_version": 1,
        "status": "unavailable",
        "reason": "report_missing",
        "phase": "evaluation",
        "deployment_status": "not_deployed",
        "forecast_available": False,
        "auto_training_enabled": False,
        "target": "next_hour_mean_pm25",
        "baseline": {"name": "Persistence", "role": "evaluation_only"},
        # Data Quality JSON contains no benchmark metrics or benchmark date.
        "benchmark": {"available": False, "evaluated_at_utc": None},
        "checked_at_utc": _edge_timestamp(now),
        "report": {
            "source": "data_quality_summary.json",
            "version": None,
            "generated_at_utc": None,
            "age_seconds": None,
            "freshness": "unknown",
            "warning_after_seconds": EDGE_AI_REPORT_WARNING_SECONDS,
        },
        "dataset": {
            "available": False,
            "model_a_samples": None,
            "model_b_samples": None,
            "weather_missing_samples": None,
            "weather_usable_percent": None,
            "first_issue_time_utc": None,
            "last_issue_time_utc": None,
        },
    }
    try:
        with Path(report_path).open("rb") as handle:
            raw = handle.read(EDGE_AI_REPORT_MAX_BYTES + 1)
    except FileNotFoundError:
        return result
    except OSError:
        result.update(status="error", reason="report_unreadable")
        return result

    if len(raw) > EDGE_AI_REPORT_MAX_BYTES:
        result.update(status="error", reason="report_too_large")
        return result

    try:
        report = json.loads(raw.decode("utf-8-sig"), parse_constant=_edge_reject_constant)
        if not isinstance(report, dict):
            raise ValueError("Report must be an object")
        generated = _edge_utc(report.get("generated_at_utc"))
        version = report.get("report_version")
        if version is not None and (type(version) is not int or version < 1):
            raise ValueError("Invalid report version")
        age = (now - generated).total_seconds()
        result["report"].update(
            version=version,
            generated_at_utc=_edge_timestamp(generated),
            age_seconds=round(age, 1),
            freshness=("clock_warning" if age < -300 else
                       "stale" if age > EDGE_AI_REPORT_WARNING_SECONDS else "recent"),
        )
        ml = report.get("ml")
        if not isinstance(ml, dict) or type(ml.get("available")) is not bool:
            raise ValueError("Missing ML summary")
        if not ml["available"]:
            result["reason"] = "dataset_unavailable"
            return result

        a, b, missing = (ml.get(key) for key in (
            "model_a_samples", "model_b_samples", "weather_missing_samples"))
        if any(type(n) is not int or n < 0 for n in (a, b, missing)):
            raise ValueError("Counts must be non-negative integers")
        if b > a or missing != a - b:
            raise ValueError("Inconsistent sample counts")
        percentage = ml.get("model_b_usable_percent")
        if (type(percentage) not in (int, float) or not math.isfinite(percentage)
                or not 0 <= percentage <= 100):
            raise ValueError("Invalid usable percentage")
        expected = 100 * b / a if a else 0
        if abs(percentage - expected) > 0.11:
            raise ValueError("Usable percentage disagrees with counts")
        first = _edge_utc(ml.get("first_issue_time_utc")) if a else None
        last = _edge_utc(ml.get("last_issue_time_utc")) if a else None
        if a and (first > last or (last - generated).total_seconds() > 300):
            raise ValueError("Invalid dataset time range")
        # Publish dataset values only after validating the entire ML summary.
        result["dataset"].update(
            available=a > 0,
            model_a_samples=a,
            model_b_samples=b,
            weather_missing_samples=missing,
            weather_usable_percent=percentage if a else None,
            first_issue_time_utc=_edge_timestamp(first) if first else None,
            last_issue_time_utc=_edge_timestamp(last) if last else None,
        )
        result.update(status="ok" if a else "unavailable",
                      reason="report_loaded" if a else "dataset_empty")
    except (ValueError, TypeError, OverflowError, RecursionError):
        # Partial writes, malformed reports and invalid encodings affect only
        # this panel. Do not expose exception text or filesystem paths.
        result.update(status="error", reason="report_invalid")
    return result


@app.route("/api/edge-ai-status")
def edge_ai_status_api():
    report_path = Path(app.config["EDGE_AI_REPORT_PATH"])
    response = jsonify(read_edge_ai_status(report_path))
    # Report availability is represented in JSON; it is not a gateway outage.
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


# ======================================================
# EDGE AI - READ-ONLY INFERENCE RESULT
# ======================================================
# Web requests read JSON only; they never import/load/train a model or query
# the sensor database. The older /api/edge-ai-status remains the DQ report API.
EDGE_AI_PREDICTION_MAX_BYTES = 256 * 1024
EDGE_AI_PREDICTION_HOUR_SECONDS = 3600
EDGE_AI_PREDICTION_CLOCK_TOLERANCE_SECONDS = 60
EDGE_AI_PREDICTION_MIN_ROWS = 480
EDGE_AI_PREDICTION_MIN_VALID_RATIO = 0.90
EDGE_AI_PREDICTION_MAX_WEATHER_MINUTES = 90

app.config.setdefault(
    "EDGE_AI_PREDICTION_PATH",
    BASE_DIR / "edge_ai_results" / "latest_prediction.json",
)


def _prediction_number(value, minimum=None, maximum=None):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("Invalid numeric field")
    if minimum is not None and value < minimum:
        raise ValueError("Number below minimum")
    if maximum is not None and value > maximum:
        raise ValueError("Number above maximum")
    return value


def _prediction_time(value):
    if not isinstance(value, str) or len(value) < 19 or len(value) > 64:
        raise ValueError("Full timestamp required")
    return _edge_utc(value)


def _prediction_unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _prediction_benchmark(raw):
    """Metrics describe a prior holdout, not accuracy of this one prediction.

    Refit edge artifacts were trained after evaluation. No benchmark date or
    link to a particular refit artifact is invented from file modification time.
    """
    absent = {"available": False, "evaluated_at_utc": None}
    if not isinstance(raw, dict) or raw.get("method") != "chronological_80_20_holdout":
        return absent
    metrics = []
    try:
        for key, model in (("persistence", "Persistence"),
                           ("random_forest_a", "RandomForest_A"),
                           ("random_forest_b", "RandomForest_B")):
            item = raw.get(key)
            if not isinstance(item, dict):
                raise ValueError("Missing benchmark row")
            samples = item.get("samples")
            if type(samples) is not int or samples < 2:
                raise ValueError("Invalid benchmark sample count")
            metrics.append({
                "model": model,
                "mae": _prediction_number(item.get("mae"), minimum=0),
                "rmse": _prediction_number(item.get("rmse"), minimum=0),
                "r2": _prediction_number(item.get("r2"), maximum=1),
                "samples": samples,
            })
        if len({m["samples"] for m in metrics}) != 1:
            raise ValueError("Test sample counts differ")
    except (ValueError, TypeError, OverflowError):
        return absent
    return {
        "available": True,
        "method": raw["method"],
        "evaluated_at_utc": None,
        "metrics": metrics,
        "test_samples": metrics[0]["samples"],
        "best_by_mae": min(metrics, key=lambda row: row["mae"])["model"],
        "best_ml_by_mae": min(metrics[1:], key=lambda row: row["mae"])["model"],
        "scope": "prior_holdout_not_refit_model_accuracy",
    }


def read_edge_ai_prediction(prediction_path: Path, now=None) -> dict:
    """Validate a saved V1 result and its validity window. No side effects.

    `prediction` holds the saved result, even when expired; consumers MUST gate
    headline forecasts on current_forecast_available / ml_forecast_available.
    `ml_inference_recorded` confirms a result in the file, not a running daemon.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    result = {
        "schema_version": 1,
        "status": "unavailable",
        "reason": "prediction_missing",
        "checked_at_utc": _edge_timestamp(now),
        "source_file": "latest_prediction.json",
        "current_forecast_available": False,
        "ml_forecast_available": False,
        "prediction": None,
        "benchmark": {"available": False, "evaluated_at_utc": None},
        "freshness": {"state": "unknown", "expires_at_utc": None,
                      "age_seconds": None, "remaining_seconds": None},
    }
    try:
        with Path(prediction_path).open("rb") as handle:
            raw_bytes = handle.read(EDGE_AI_PREDICTION_MAX_BYTES + 1)
    except FileNotFoundError:
        return result
    except OSError:
        result.update(status="error", reason="prediction_unreadable")
        return result
    if len(raw_bytes) > EDGE_AI_PREDICTION_MAX_BYTES:
        result.update(status="error", reason="prediction_too_large")
        return result

    try:
        raw = json.loads(raw_bytes.decode("utf-8-sig"),
                         parse_constant=_edge_reject_constant,
                         object_pairs_hook=_prediction_unique_object)
        if not isinstance(raw, dict) or raw.get("status") not in {"ok", "fallback", "unavailable"}:
            raise ValueError("Invalid result state")
        issue, source, start, end, generated = (
            _prediction_time(raw.get(key)) for key in (
                "issue_time_utc", "source_hour_start_utc", "target_hour_start_utc",
                "target_hour_end_utc", "generated_at_utc"))
        hour = EDGE_AI_PREDICTION_HOUR_SECONDS
        if any(t.minute or t.second or t.microsecond for t in (issue, source, start, end)):
            raise ValueError("Hourly boundaries required")
        if (start != issue or (start - source).total_seconds() != hour
                or (end - start).total_seconds() != hour or generated < issue):
            raise ValueError("Unexpected source/target contract")
        if (issue > now or (generated - now).total_seconds() > EDGE_AI_PREDICTION_CLOCK_TOLERANCE_SECONDS):
            result.update(status="error", reason="prediction_clock_warning")
            return result

        result["benchmark"] = _prediction_benchmark(raw.get("benchmark"))
        result["freshness"] = {
            "state": "expired" if now >= end else "fresh",
            "expires_at_utc": _edge_timestamp(end),
            "age_seconds": round((now - generated).total_seconds(), 1),
            "remaining_seconds": round((end - now).total_seconds(), 1),
        }
        if raw["status"] == "unavailable":
            result["reason"] = "inference_unavailable"
            return result

        qa = raw.get("source_qa")
        if not isinstance(qa, dict):
            raise ValueError("Missing source QA")
        total, valid = qa.get("total_rows"), qa.get("valid_rows")
        ratio = _prediction_number(qa.get("valid_ratio"), minimum=0, maximum=1)
        if (type(total) is not int or type(valid) is not int
                or total < EDGE_AI_PREDICTION_MIN_ROWS or valid < 0 or valid > total
                or ratio < EDGE_AI_PREDICTION_MIN_VALID_RATIO
                or abs(ratio - valid / total) > 0.00011):
            raise ValueError("Source hour fails project QA")
        model = raw.get("model")
        if model not in {"RandomForest_A", "RandomForest_B"} or raw.get("model_status") != "experimental":
            raise ValueError("Unsupported model contract")
        persistence = _prediction_number(raw.get("persistence_forecast_pm25"), minimum=0)
        selected = _prediction_number(raw.get("selected_forecast_pm25"), minimum=0)
        if raw.get("selected_method") != "Persistence" or not math.isclose(selected, persistence, rel_tol=1e-9, abs_tol=1e-6):
            raise ValueError("Unsupported selection contract")
        weather = raw.get("weather")
        if not isinstance(weather, dict) or type(weather.get("available")) is not bool:
            raise ValueError("Invalid weather status")
        clean_weather = {"available": weather["available"]}
        if weather["available"]:
            fetched = _prediction_time(weather.get("forecast_fetched_at_utc"))
            age = (issue - fetched).total_seconds() / 60
            if age < 0 or age > EDGE_AI_PREDICTION_MAX_WEATHER_MINUTES:
                raise ValueError("Weather outside allowed issue-time window")
            clean_weather.update(forecast_fetched_at_utc=_edge_timestamp(fetched),
                                 forecast_age_minutes=round(age, 1),
                                 forecast_lead_minutes=round((start-fetched).total_seconds()/60, 1))
        ml = None
        if raw["status"] == "ok":
            if raw.get("edge_inference") is not True or raw.get("inference_location") != "Raspberry Pi":
                raise ValueError("Missing local inference evidence")
            if model == "RandomForest_B" and not weather["available"]:
                raise ValueError("Model B needs weather")
            ml = _prediction_number(raw.get("experimental_ml_forecast_pm25"), minimum=0)
        elif raw.get("experimental_ml_forecast_pm25") is not None:
            raise ValueError("Fallback cannot contain an ML result")
        runtime = raw.get("runtime_ms")
        if runtime is not None:
            runtime = _prediction_number(runtime, minimum=0)
        fallback = raw.get("fallback_reason")
        known_reasons = {"weather_forecast_unavailable", "feature_value_missing", "model_unavailable",
                         "model_error", "feature_schema_mismatch"}
        clean_fallback = (fallback if fallback in known_reasons else "ml_unavailable") if raw["status"] == "fallback" else None
        prediction = {
            "file_status": raw["status"],
            "ml_inference_recorded": ml is not None,
            "model": model, "model_status": "experimental",
            "inference_location": "Raspberry Pi" if ml is not None else None,
            "generated_at_utc": _edge_timestamp(generated),
            "issue_time_utc": _edge_timestamp(issue),
            "source_hour_start_utc": _edge_timestamp(source),
            "target_hour_start_utc": _edge_timestamp(start),
            "target_hour_end_utc": _edge_timestamp(end),
            "persistence_forecast_pm25": persistence,
            "experimental_ml_forecast_pm25": ml,
            "selected_method": "Persistence", "selected_forecast_pm25": selected,
            "fallback_reason": clean_fallback,
            "source_qa": {"total_rows": total, "valid_rows": valid, "valid_ratio": ratio},
            "weather": clean_weather, "runtime_ms": runtime,
            "auto_training_enabled": raw.get("auto_training_enabled") if type(raw.get("auto_training_enabled")) is bool else None,
        }
        result["prediction"] = prediction
        expired = now >= end
        result.update(
            status="stale" if expired else raw["status"],
            reason="target_window_expired" if expired else (clean_fallback or "prediction_loaded"),
            current_forecast_available=not expired,
            ml_forecast_available=not expired and ml is not None,
        )
    except (ValueError, TypeError, OverflowError, RecursionError):
        # Do not leak filesystem paths, half-written data, non-finite values,
        # or a "success" state from a malformed/untrusted JSON record.
        result.update(status="error", reason="prediction_invalid", prediction=None,
                      current_forecast_available=False, ml_forecast_available=False)
        result["benchmark"] = {"available": False, "evaluated_at_utc": None}
    return result


@app.route("/api/edge-ai-prediction")
def edge_ai_prediction_api():
    payload = read_edge_ai_prediction(Path(app.config["EDGE_AI_PREDICTION_PATH"]))
    response = jsonify(payload)
    # JSON status is specific to predictions, not an outage of the gateway.
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


# ======================================================
# MAIN
# ======================================================

if __name__ == "__main__":

    print()

    print(
        "======================================"
    )

    print(
        " Environment Monitoring Dashboard"
    )

    print(
        "======================================"
    )

    print(
        f"Database: {DB_PATH}"
    )

    print(
        "Dashboard:"
    )

    print(
        "http://0.0.0.0:5000"
    )

    print(
        "AQI API:"
    )

    print(
        "http://0.0.0.0:5000/api/aqi"
    )

    print(
        "======================================"
    )

    app.run(
        host="0.0.0.0",
        port=5000,
        debug=False
    )
