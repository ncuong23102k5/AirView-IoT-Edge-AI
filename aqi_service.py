import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "environment.db"

# ======================================================
# PROJECT QA RULES FOR HOURLY PMS DATA
# ======================================================
# These are project-level quality checks, not official VN_AQI thresholds.
# A completed hour is accepted only if:
#   1) it contains at least MIN_TOTAL_ROWS sensor records, and
#   2) at least MIN_VALID_RATIO of those records have a valid PMS frame.
#
# Current station data is typically ~528-590 rows/hour with ~93-97%
# valid PMS frames, so a fixed valid_rows >= 540 rule was too strict.
MIN_TOTAL_ROWS = 480
MIN_VALID_RATIO = 0.90

DB_TIMEOUT_SECONDS = 5.0
DB_BUSY_TIMEOUT_MS = 5000

# ======================================================
# VN_AQI BREAKPOINTS (PM2.5 / PM10)
# ======================================================

AQI_LEVELS = [
    0,
    50,
    100,
    150,
    200,
    300,
    400,
    500,
]

PM25_BREAKPOINTS = [
    0,
    25,
    50,
    80,
    150,
    250,
    350,
    500,
]

PM10_BREAKPOINTS = [
    0,
    50,
    150,
    250,
    350,
    420,
    500,
    600,
]


# ======================================================
# AQI CATEGORY
# ======================================================

def get_category(aqi):
    if aqi is None:
        return "Không đủ dữ liệu"

    if aqi <= 50:
        return "Tốt"
    if aqi <= 100:
        return "Trung bình"
    if aqi <= 150:
        return "Kém"
    if aqi <= 200:
        return "Xấu"
    if aqi <= 300:
        return "Rất xấu"

    return "Nguy hại"


# ======================================================
# AQI INTERPOLATION
# ======================================================

def interpolate_aqi(concentration, breakpoints):
    """
    Linear interpolation using VN_AQI breakpoints.
    """

    if concentration is None:
        return None

    concentration = max(0.0, float(concentration))

    if concentration >= breakpoints[-1]:
        return 500

    for i in range(len(breakpoints) - 1):
        bp_low = breakpoints[i]
        bp_high = breakpoints[i + 1]

        if bp_low <= concentration <= bp_high:
            aqi_low = AQI_LEVELS[i]
            aqi_high = AQI_LEVELS[i + 1]

            aqi = (
                (aqi_high - aqi_low)
                / (bp_high - bp_low)
                * (concentration - bp_low)
                + aqi_low
            )

            return round(aqi)

    return None


# ======================================================
# HOURLY DATA QUALITY
# ======================================================

def evaluate_hour_quality(total_rows, valid_rows):
    """
    Return:
        (is_valid, reason, valid_ratio)

    Project QA rule:
        total_rows >= MIN_TOTAL_ROWS
        valid_rows / total_rows >= MIN_VALID_RATIO
    """

    total_rows = int(total_rows or 0)
    valid_rows = int(valid_rows or 0)

    if total_rows <= 0:
        return False, "missing_hour", None

    valid_ratio = valid_rows / total_rows

    if total_rows < MIN_TOTAL_ROWS:
        return False, "too_few_total_rows", valid_ratio

    if valid_ratio < MIN_VALID_RATIO:
        return False, "low_valid_ratio", valid_ratio

    return True, "ok", valid_ratio


# ======================================================
# VN_AQI NOWCAST
# ======================================================

def calculate_nowcast(values):
    """
    values[0] = c1 = most recent completed hour
    values[11] = c12 = oldest hour in the 12-hour window

    Missing hours are represented by None.

    VN_AQI rule:
      - at least 2 of c1, c2, c3 must exist;
      - w* = Cmin / Cmax;
      - if w* <= 0.5, use w = 0.5 and the special unnormalised
        series 0.5*c1 + 0.5^2*c2 + ... + 0.5^12*c12;
      - if w* > 0.5, use the normalised weighted mean with w^(i-1);
      - if ci is missing, its weight is treated as 0.
    """

    if len(values) != 12:
        raise ValueError("Nowcast cần đúng 12 vị trí giờ")

    if sum(value is not None for value in values[:3]) < 2:
        return None

    valid_values = [
        float(value)
        for value in values
        if value is not None
    ]

    if not valid_values:
        return None

    c_min = min(valid_values)
    c_max = max(valid_values)

    if c_max == 0:
        return 0.0

    w_star = c_min / c_max

    # Official special case for w = 0.5.
    if w_star <= 0.5:
        nowcast = 0.0

        for i, value in enumerate(values):
            if value is None:
                continue

            # c1 uses 0.5^1, c2 uses 0.5^2, ...
            weight = 0.5 ** (i + 1)
            nowcast += weight * float(value)

        return nowcast

    # w > 0.5: normalised weighted mean.
    w = w_star
    numerator = 0.0
    denominator = 0.0

    for i, value in enumerate(values):
        if value is None:
            continue

        weight = w ** i
        numerator += weight * float(value)
        denominator += weight

    if denominator == 0:
        return None

    return numerator / denominator


# ======================================================
# LOAD 12 COMPLETED HOURLY PM VALUES
# ======================================================

def get_hourly_pm():
    """
    Load the 12 most recent COMPLETED UTC hours.

    The current partial hour is excluded.
    PMS-invalid frames are excluded from PM averages.
    """

    now_utc = datetime.now(timezone.utc)

    current_hour = now_utc.replace(
        minute=0,
        second=0,
        microsecond=0,
    )

    first_hour = current_hour - timedelta(hours=1)
    oldest_hour = current_hour - timedelta(hours=12)

    conn = None

    try:
        conn = sqlite3.connect(
            DB_PATH,
            timeout=DB_TIMEOUT_SECONDS,
        )
        conn.row_factory = sqlite3.Row
        conn.execute(
            f"PRAGMA busy_timeout = {DB_BUSY_TIMEOUT_MS}"
        )

        rows = conn.execute(
            """
            SELECT
                strftime(
                    '%Y-%m-%d %H:00:00',
                    timestamp_utc
                ) AS hour_utc,

                COUNT(*) AS total_rows,

                SUM(
                    CASE
                        WHEN pms_valid = 1
                         AND pm25 IS NOT NULL
                         AND pm10 IS NOT NULL
                         AND pm25 >= 0
                         AND pm10 >= 0
                        THEN 1
                        ELSE 0
                    END
                ) AS valid_rows,

                AVG(
                    CASE
                        WHEN pms_valid = 1
                         AND pm25 IS NOT NULL
                         AND pm25 >= 0
                        THEN pm25
                    END
                ) AS pm25_avg,

                AVG(
                    CASE
                        WHEN pms_valid = 1
                         AND pm10 IS NOT NULL
                         AND pm10 >= 0
                        THEN pm10
                    END
                ) AS pm10_avg

            FROM sensor_data

            WHERE timestamp_utc >= ?
              AND timestamp_utc < ?

            GROUP BY hour_utc
            ORDER BY hour_utc DESC
            """,
            (
                oldest_hour.strftime("%Y-%m-%d %H:%M:%S"),
                current_hour.strftime("%Y-%m-%d %H:%M:%S"),
            ),
        ).fetchall()

    finally:
        if conn is not None:
            conn.close()

    rows_by_hour = {
        row["hour_utc"]: row
        for row in rows
    }

    result = []

    for i in range(12):
        hour = first_hour - timedelta(hours=i)
        hour_key = hour.strftime("%Y-%m-%d %H:00:00")
        row = rows_by_hour.get(hour_key)

        if row is None:
            result.append(
                {
                    "hour_utc": hour_key,
                    "valid": False,
                    "quality_reason": "missing_hour",
                    "total_rows": 0,
                    "valid_rows": 0,
                    "valid_ratio": None,
                    "valid_percent": None,
                    "pm25": None,
                    "pm10": None,
                }
            )
            continue

        total_rows = int(row["total_rows"] or 0)
        valid_rows = int(row["valid_rows"] or 0)

        hour_valid, reason, valid_ratio = evaluate_hour_quality(
            total_rows,
            valid_rows,
        )

        result.append(
            {
                "hour_utc": hour_key,
                "valid": hour_valid,
                "quality_reason": reason,
                "total_rows": total_rows,
                "valid_rows": valid_rows,
                "valid_ratio": (
                    round(valid_ratio, 4)
                    if valid_ratio is not None
                    else None
                ),
                "valid_percent": (
                    round(valid_ratio * 100, 1)
                    if valid_ratio is not None
                    else None
                ),
                "pm25": (
                    round(row["pm25_avg"], 2)
                    if hour_valid
                    and row["pm25_avg"] is not None
                    else None
                ),
                "pm10": (
                    round(row["pm10_avg"], 2)
                    if hour_valid
                    and row["pm10_avg"] is not None
                    else None
                ),
            }
        )

    return result


# ======================================================
# DUST AQI RESULT
# ======================================================

def calculate_dust_aqi():
    hourly = get_hourly_pm()

    pm25_values = [
        row["pm25"]
        for row in hourly
    ]

    pm10_values = [
        row["pm10"]
        for row in hourly
    ]

    valid_hours_pm25 = sum(
        value is not None
        for value in pm25_values
    )

    valid_hours_pm10 = sum(
        value is not None
        for value in pm10_values
    )

    pm25_nowcast = calculate_nowcast(pm25_values)
    pm10_nowcast = calculate_nowcast(pm10_values)

    aqi_pm25 = interpolate_aqi(
        pm25_nowcast,
        PM25_BREAKPOINTS,
    )

    aqi_pm10 = interpolate_aqi(
        pm10_nowcast,
        PM10_BREAKPOINTS,
    )

    common = {
        "pm25_nowcast": (
            round(pm25_nowcast, 1)
            if pm25_nowcast is not None
            else None
        ),
        "pm10_nowcast": (
            round(pm10_nowcast, 1)
            if pm10_nowcast is not None
            else None
        ),
        "aqi_pm25": aqi_pm25,
        "aqi_pm10": aqi_pm10,
        "valid_hours_pm25": valid_hours_pm25,
        "valid_hours_pm10": valid_hours_pm10,
        "latest_complete_hour_utc": hourly[0]["hour_utc"],
        "qa": {
            "min_total_rows_per_hour": MIN_TOTAL_ROWS,
            "min_valid_ratio": MIN_VALID_RATIO,
            "min_valid_percent": round(MIN_VALID_RATIO * 100, 1),
        },
        "hourly": hourly,
    }

    available = [
        value
        for value in [aqi_pm25, aqi_pm10]
        if value is not None
    ]

    if not available:
        return {
            "status": "insufficient_data",
            "aqi": None,
            "category": "Không đủ dữ liệu",
            "dominant_pollutant": None,
            **common,
        }

    dust_aqi = max(available)

    if (
        aqi_pm25 is not None
        and (
            aqi_pm10 is None
            or aqi_pm25 >= aqi_pm10
        )
    ):
        dominant = "PM2.5"
    else:
        dominant = "PM10"

    return {
        "status": "ok",
        "aqi": dust_aqi,
        "category": get_category(dust_aqi),
        "dominant_pollutant": dominant,
        **common,
    }


# ======================================================
# CLI TEST / DEBUG
# ======================================================

if __name__ == "__main__":
    result = calculate_dust_aqi()

    print(
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2,
        )
    )
