#!/usr/bin/env python3
import argparse
import csv
import json
import os
import sqlite3
import statistics
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


DEFAULT_BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = DEFAULT_BASE_DIR / "environment.db"
DEFAULT_ML_CSV = DEFAULT_BASE_DIR / "ml_pm25_hourly.csv"
DEFAULT_OUTPUT_DIR = DEFAULT_BASE_DIR / "data_quality_results"

# Project QA rules already used by the AQI/ML pipeline.
# These are project choices, not official VN_AQI thresholds.
DEFAULT_MIN_TOTAL_ROWS = 480
DEFAULT_MIN_VALID_RATIO = 0.90

# Weather service is expected every 15 minutes.
DEFAULT_WEATHER_INTERVAL_MINUTES = 15
DEFAULT_WEATHER_GAP_THRESHOLD_MINUTES = 20
DEFAULT_WEATHER_STALE_THRESHOLD_MINUTES = 45


def parse_time(value):
    if value is None:
        return None

    text = str(value).strip()

    if not text:
        return None

    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = datetime.strptime(
            text,
            "%Y-%m-%d %H:%M:%S",
        )

    # SQLite timestamps in this project are UTC but usually timezone-naive.
    # Normalize offset-aware inputs to UTC-naive so comparisons remain safe.
    if parsed.tzinfo is not None:
        parsed = (
            parsed
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
        )

    return parsed


def floor_hour(dt):
    return dt.replace(
        minute=0,
        second=0,
        microsecond=0,
    )


def ceil_hour(dt):
    floored = floor_hour(dt)

    if dt == floored:
        return floored

    return floored + timedelta(hours=1)


def create_snapshot(source_db):
    """
    Create a consistent SQLite snapshot so the report never performs
    heavy analysis directly against the live IoT database.
    """

    fd, tmp_name = tempfile.mkstemp(
        prefix="airview_dq_snapshot_",
        suffix=".db",
    )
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
        src.execute(
            "PRAGMA busy_timeout = 10000"
        )

        dst = sqlite3.connect(
            snapshot_path
        )

        src.backup(dst)
        dst.commit()

    finally:
        if dst is not None:
            dst.close()

        if src is not None:
            src.close()

    return snapshot_path


def table_exists(conn, table_name):
    row = conn.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table'
          AND name = ?
        LIMIT 1
        """,
        (table_name,),
    ).fetchone()

    return row is not None


def calculate_sensor_summary(
    conn,
    min_total_rows,
    min_valid_ratio,
):
    conn.row_factory = sqlite3.Row

    base = conn.execute(
        """
        SELECT
            MIN(timestamp_utc) AS min_time,
            MAX(timestamp_utc) AS max_time,
            COUNT(*) AS total_rows,

            SUM(
                CASE
                    WHEN pms_valid = 1
                    THEN 1
                    ELSE 0
                END
            ) AS pms_valid_rows,

            AVG(wifi_rssi) AS avg_rssi,
            MIN(wifi_rssi) AS worst_rssi,
            MAX(wifi_rssi) AS best_rssi

        FROM sensor_data
        """
    ).fetchone()

    total_rows = int(
        base["total_rows"] or 0
    )

    pms_valid_rows = int(
        base["pms_valid_rows"] or 0
    )

    pms_valid_percent = (
        100.0
        * pms_valid_rows
        / total_rows
        if total_rows
        else 0.0
    )

    min_time = parse_time(
        base["min_time"]
    )

    max_time = parse_time(
        base["max_time"]
    )

    # --------------------------------------------------
    # Sampling interval
    # --------------------------------------------------

    timestamp_rows = conn.execute(
        """
        SELECT timestamp_utc
        FROM sensor_data
        WHERE timestamp_utc IS NOT NULL
        ORDER BY datetime(timestamp_utc), id
        """
    ).fetchall()

    intervals = []
    previous = None

    for row in timestamp_rows:
        current = parse_time(
            row["timestamp_utc"]
        )

        if current is None:
            continue

        if previous is not None:
            delta = (
                current - previous
            ).total_seconds()

            # Ignore zero/negative duplicates and very large outages
            # when describing the normal sampling interval.
            if 0 < delta <= 300:
                intervals.append(delta)

        previous = current

    median_interval = (
        statistics.median(intervals)
        if intervals
        else None
    )

    mean_interval = (
        statistics.mean(intervals)
        if intervals
        else None
    )

    estimated_samples_per_hour = (
        3600.0 / median_interval
        if median_interval
        and median_interval > 0
        else None
    )

    # --------------------------------------------------
    # Hourly quality
    # --------------------------------------------------

    hourly_rows = conn.execute(
        """
        SELECT
            strftime(
                '%Y-%m-%d %H:00:00',
                timestamp_utc
            ) AS hour_start_utc,

            COUNT(*) AS total_rows,

            SUM(
                CASE
                    WHEN pms_valid = 1
                    THEN 1
                    ELSE 0
                END
            ) AS valid_rows,

            AVG(
                CASE
                    WHEN pms_valid = 1
                    THEN pm25
                END
            ) AS pm25_avg,

            AVG(
                CASE
                    WHEN pms_valid = 1
                    THEN pm10
                END
            ) AS pm10_avg

        FROM sensor_data

        GROUP BY hour_start_utc
        ORDER BY hour_start_utc ASC
        """
    ).fetchall()

    complete_start = (
        ceil_hour(min_time)
        if min_time
        else None
    )

    complete_end = (
        floor_hour(max_time)
        if max_time
        else None
    )

    hourly = []

    for row in hourly_rows:
        hour_start = parse_time(
            row["hour_start_utc"]
        )

        total = int(
            row["total_rows"] or 0
        )

        valid_rows = int(
            row["valid_rows"] or 0
        )

        valid_ratio = (
            valid_rows / total
            if total
            else 0.0
        )

        is_complete_hour = (
            complete_start is not None
            and complete_end is not None
            and hour_start is not None
            and complete_start
            <= hour_start
            < complete_end
        )

        qa_valid = (
            total >= min_total_rows
            and valid_ratio
            >= min_valid_ratio
            and row["pm25_avg"]
            is not None
            and row["pm10_avg"]
            is not None
        )

        reason = "ok"

        if total < min_total_rows:
            reason = (
                "insufficient_total_rows"
            )

        elif valid_ratio < min_valid_ratio:
            reason = (
                "low_pms_valid_ratio"
            )

        elif (
            row["pm25_avg"] is None
            or row["pm10_avg"] is None
        ):
            reason = "missing_pm"

        hourly.append(
            {
                "hour_start_utc":
                    row["hour_start_utc"],

                "total_rows":
                    total,

                "valid_rows":
                    valid_rows,

                "valid_ratio":
                    valid_ratio,

                "valid_percent":
                    valid_ratio * 100.0,

                "pm25_avg":
                    row["pm25_avg"],

                "pm10_avg":
                    row["pm10_avg"],

                "complete_hour":
                    is_complete_hour,

                "qa_valid":
                    qa_valid,

                "quality_reason":
                    reason,
            }
        )

    complete_hours = [
        row
        for row in hourly
        if row["complete_hour"]
    ]

    valid_complete_hours = [
        row
        for row in complete_hours
        if row["qa_valid"]
    ]

    hourly_coverage_percent = (
        100.0
        * len(valid_complete_hours)
        / len(complete_hours)
        if complete_hours
        else 0.0
    )

    complete_totals = [
        row["total_rows"]
        for row in complete_hours
    ]

    # Most recent 12 complete hours.
    recent_complete = (
        complete_hours[-12:]
        if complete_hours
        else []
    )

    recent_valid = sum(
        1
        for row in recent_complete
        if row["qa_valid"]
    )

    return {
        "period_start_utc":
            base["min_time"],

        "period_end_utc":
            base["max_time"],

        "total_records":
            total_rows,

        "pms_valid_records":
            pms_valid_rows,

        "pms_valid_percent":
            pms_valid_percent,

        "avg_rssi_dbm":
            base["avg_rssi"],

        "worst_rssi_dbm":
            base["worst_rssi"],

        "best_rssi_dbm":
            base["best_rssi"],

        "median_sample_interval_seconds":
            median_interval,

        "mean_sample_interval_seconds":
            mean_interval,

        "estimated_samples_per_hour":
            estimated_samples_per_hour,

        "hourly_bins_total":
            len(hourly),

        "complete_hourly_bins":
            len(complete_hours),

        "valid_complete_hours":
            len(valid_complete_hours),

        "hourly_coverage_percent":
            hourly_coverage_percent,

        "avg_rows_per_complete_hour":
            (
                statistics.mean(
                    complete_totals
                )
                if complete_totals
                else None
            ),

        "min_rows_per_complete_hour":
            (
                min(complete_totals)
                if complete_totals
                else None
            ),

        "max_rows_per_complete_hour":
            (
                max(complete_totals)
                if complete_totals
                else None
            ),

        "recent_12_complete_hours":
            len(recent_complete),

        "recent_12_valid_hours":
            recent_valid,

        "hourly_rows":
            hourly,
    }


def calculate_resets(conn):
    """
    Detect ESP32 restarts from decreases in uptime_ms.

    Important: reset detection follows sensor_data.id (database insertion
    order), not timestamp_utc. Raspberry Pi timestamps can occasionally be
    written out of chronological order; ordering by timestamp can therefore
    create false uptime decreases.
    """

    conn.row_factory = sqlite3.Row

    rows = conn.execute(
        """
        WITH x AS (
            SELECT
                id,
                timestamp_utc,
                uptime_ms,
                LAG(uptime_ms) OVER (
                    ORDER BY id
                ) AS previous_uptime
            FROM sensor_data
            WHERE uptime_ms IS NOT NULL
        )
        SELECT
            id,
            timestamp_utc,
            previous_uptime,
            uptime_ms
        FROM x
        WHERE previous_uptime IS NOT NULL
          AND uptime_ms < previous_uptime
        ORDER BY id ASC
        """
    ).fetchall()

    return [
        {
            "record_id": int(row["id"]),
            "timestamp_utc": row["timestamp_utc"],
            "previous_uptime_ms": row["previous_uptime"],
            "new_uptime_ms": row["uptime_ms"],
        }
        for row in rows
    ]


def summarize_resets(resets, reference_time):
    """
    Summarize reset evidence without inferring reset cause.

    Recent windows are relative to the latest sensor timestamp in the
    snapshot, not wall-clock time, so reports remain reproducible.
    """

    reference_time = parse_time(reference_time)

    by_day = {}
    parsed_events = []

    for event in resets:
        event_time = parse_time(
            event.get("timestamp_utc")
        )

        if event_time is None:
            continue

        parsed_events.append(
            (event, event_time)
        )

        day = event_time.strftime(
            "%Y-%m-%d"
        )

        by_day[day] = (
            by_day.get(day, 0) + 1
        )

    last_24h_count = 0
    last_7d_count = 0

    if reference_time is not None:
        cutoff_24h = (
            reference_time
            - timedelta(hours=24)
        )
        cutoff_7d = (
            reference_time
            - timedelta(days=7)
        )

        for _, event_time in parsed_events:
            if (
                cutoff_24h
                <= event_time
                <= reference_time
            ):
                last_24h_count += 1

            if (
                cutoff_7d
                <= event_time
                <= reference_time
            ):
                last_7d_count += 1

    latest_event = (
        resets[-1]
        if resets
        else None
    )

    latest_reset_utc = (
        latest_event["timestamp_utc"]
        if latest_event
        else None
    )

    hours_since_latest = None

    if (
        reference_time is not None
        and latest_reset_utc is not None
    ):
        latest_time = parse_time(
            latest_reset_utc
        )

        if (
            latest_time is not None
            and latest_time <= reference_time
        ):
            hours_since_latest = (
                reference_time
                - latest_time
            ).total_seconds() / 3600.0

    by_day_rows = [
        {
            "date_utc": day,
            "reset_count": count,
        }
        for day, count
        in sorted(by_day.items())
    ]

    return {
        "count": len(resets),
        "detection_order": "sensor_data.id",
        "reference_time_utc": (
            reference_time.strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            if reference_time
            else None
        ),
        "latest_reset_utc":
            latest_reset_utc,
        "latest_reset_record_id": (
            latest_event["record_id"]
            if latest_event
            else None
        ),
        "hours_since_latest_reset":
            hours_since_latest,
        "last_24h_count":
            last_24h_count,
        "last_7d_count":
            last_7d_count,
        "by_day":
            by_day,
        "by_day_rows":
            by_day_rows,
        "events":
            resets,
    }


def calculate_weather_summary(
    conn,
    interval_minutes,
    gap_threshold_minutes,
    stale_threshold_minutes,
    reference_time=None,
):
    conn.row_factory = sqlite3.Row

    reference_time = parse_time(
        reference_time
    )

    if not table_exists(
        conn,
        "weather_current",
    ):
        return {
            "available": False,
            "reason":
                "weather_current table missing",
            "gaps": [],
        }

    base = conn.execute(
        """
        SELECT
            MIN(fetched_at_utc)
                AS min_time,
            MAX(fetched_at_utc)
                AS max_time,
            COUNT(*)
                AS total_records
        FROM weather_current
        """
    ).fetchone()

    total_records = int(
        base["total_records"] or 0
    )

    min_time = parse_time(
        base["min_time"]
    )

    max_time = parse_time(
        base["max_time"]
    )

    timestamp_rows = conn.execute(
        """
        SELECT fetched_at_utc
        FROM weather_current
        WHERE fetched_at_utc IS NOT NULL
        ORDER BY
            datetime(fetched_at_utc),
            id
        """
    ).fetchall()

    times = [
        parse_time(
            row["fetched_at_utc"]
        )
        for row in timestamp_rows
    ]

    times = [
        value
        for value in times
        if value is not None
    ]

    gaps = []
    estimated_missing = 0

    for previous, current in zip(
        times,
        times[1:],
    ):
        gap_minutes = (
            current - previous
        ).total_seconds() / 60.0

        if (
            gap_minutes
            > gap_threshold_minutes
        ):
            missing_count = max(
                int(
                    round(
                        gap_minutes
                        / interval_minutes
                    )
                ) - 1,
                0,
            )

            estimated_missing += (
                missing_count
            )

            gaps.append(
                {
                    "previous_fetched_at_utc":
                        previous.strftime(
                            "%Y-%m-%d %H:%M:%S"
                        ),
                    "next_fetched_at_utc":
                        current.strftime(
                            "%Y-%m-%d %H:%M:%S"
                        ),
                    "gap_minutes":
                        gap_minutes,
                    "estimated_missing_fetches":
                        missing_count,
                }
            )

    expected_records = None
    coverage_percent = None

    if (
        min_time is not None
        and max_time is not None
    ):
        span_minutes = (
            max_time - min_time
        ).total_seconds() / 60.0

        expected_records = (
            int(
                round(
                    span_minutes
                    / interval_minutes
                )
            )
            + 1
        )

        if expected_records > 0:
            coverage_percent = min(
                100.0,
                100.0
                * total_records
                / expected_records,
            )

    longest_gap = max(
        (
            gap["gap_minutes"]
            for gap in gaps
        ),
        default=0.0,
    )

    # --------------------------------------------------
    # Recent weather status
    # --------------------------------------------------

    latest_fetch_age_minutes = None
    current_status = "unknown"

    if (
        reference_time is not None
        and max_time is not None
    ):
        latest_fetch_age_minutes = max(
            0.0,
            (
                reference_time - max_time
            ).total_seconds() / 60.0,
        )

        current_status = (
            "fresh"
            if latest_fetch_age_minutes
            <= stale_threshold_minutes
            else "stale"
        )

    def gap_intersects_window(
        gap,
        cutoff,
        window_end,
    ):
        previous = parse_time(
            gap[
                "previous_fetched_at_utc"
            ]
        )
        current = parse_time(
            gap[
                "next_fetched_at_utc"
            ]
        )

        if (
            previous is None
            or current is None
        ):
            return False

        return (
            current >= cutoff
            and previous <= window_end
        )

    recent_24h_gaps = []
    recent_7d_gaps = []

    if reference_time is not None:
        cutoff_24h = (
            reference_time
            - timedelta(hours=24)
        )
        cutoff_7d = (
            reference_time
            - timedelta(days=7)
        )

        recent_24h_gaps = [
            gap
            for gap in gaps
            if gap_intersects_window(
                gap,
                cutoff_24h,
                reference_time,
            )
        ]

        recent_7d_gaps = [
            gap
            for gap in gaps
            if gap_intersects_window(
                gap,
                cutoff_7d,
                reference_time,
            )
        ]

    recent_24h_longest = max(
        (
            gap["gap_minutes"]
            for gap in recent_24h_gaps
        ),
        default=0.0,
    )

    recent_7d_longest = max(
        (
            gap["gap_minutes"]
            for gap in recent_7d_gaps
        ),
        default=0.0,
    )

    # --------------------------------------------------
    # Forecast cycle completeness
    # --------------------------------------------------

    forecast = {
        "available": False,
    }

    if table_exists(
        conn,
        "weather_forecast",
    ):
        forecast_total = conn.execute(
            """
            SELECT COUNT(*)
            FROM weather_forecast
            """
        ).fetchone()[0]

        cycle_rows = conn.execute(
            """
            SELECT
                fetched_at_utc,
                COUNT(*) AS records
            FROM weather_forecast
            GROUP BY fetched_at_utc
            ORDER BY fetched_at_utc
            """
        ).fetchall()

        cycle_counts = [
            int(row["records"])
            for row in cycle_rows
        ]

        forecast = {
            "available":
                True,
            "total_records":
                int(
                    forecast_total or 0
                ),
            "fetch_cycles":
                len(cycle_counts),
            "avg_records_per_cycle":
                (
                    statistics.mean(
                        cycle_counts
                    )
                    if cycle_counts
                    else None
                ),
            "min_records_per_cycle":
                (
                    min(cycle_counts)
                    if cycle_counts
                    else None
                ),
            "max_records_per_cycle":
                (
                    max(cycle_counts)
                    if cycle_counts
                    else None
                ),
            "cycles_below_6_records":
                sum(
                    1
                    for value
                    in cycle_counts
                    if value < 6
                ),
        }

    return {
        "available":
            True,
        "period_start_utc":
            base["min_time"],
        "period_end_utc":
            base["max_time"],
        "total_records":
            total_records,
        "expected_records_15min":
            expected_records,
        "coverage_percent":
            coverage_percent,
        "gap_count_over_threshold":
            len(gaps),
        "longest_gap_minutes":
            longest_gap,
        "estimated_missing_fetches":
            estimated_missing,
        "latest_fetch_utc":
            base["max_time"],
        "reference_time_utc":
            (
                reference_time.strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                if reference_time
                else None
            ),
        "latest_fetch_age_minutes":
            latest_fetch_age_minutes,
        "stale_threshold_minutes":
            stale_threshold_minutes,
        "current_status":
            current_status,
        "recent_24h_gap_count":
            len(recent_24h_gaps),
        "recent_24h_longest_gap_minutes":
            recent_24h_longest,
        "recent_7d_gap_count":
            len(recent_7d_gaps),
        "recent_7d_longest_gap_minutes":
            recent_7d_longest,
        "gaps":
            gaps,
        "forecast":
            forecast,
    }


def calculate_ml_summary(
    ml_csv_path,
):
    if not ml_csv_path.exists():
        return {
            "available": False,
            "path": str(
                ml_csv_path
            ),
        }

    total = 0
    model_b = 0
    first_issue = None
    last_issue = None

    with ml_csv_path.open(
        "r",
        encoding="utf-8",
        newline="",
    ) as file:
        reader = csv.DictReader(file)

        for row in reader:
            total += 1

            issue = row.get(
                "issue_time_utc"
            )

            if (
                first_issue is None
                and issue
            ):
                first_issue = issue

            if issue:
                last_issue = issue

            if (
                row.get(
                    "weather_available"
                )
                == "1"
            ):
                model_b += 1

    weather_missing = (
        total - model_b
    )

    model_b_percent = (
        100.0
        * model_b
        / total
        if total
        else 0.0
    )

    return {
        "available":
            True,

        "path":
            str(
                ml_csv_path
            ),

        "model_a_samples":
            total,

        "model_b_samples":
            model_b,

        "weather_missing_samples":
            weather_missing,

        "model_b_usable_percent":
            model_b_percent,

        "first_issue_time_utc":
            first_issue,

        "last_issue_time_utc":
            last_issue,
    }


def write_csv(
    path,
    rows,
    fieldnames,
):
    with path.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames,
        )

        writer.writeheader()

        for row in rows:
            writer.writerow(row)


def fmt_number(value, digits=1):
    if value is None:
        return "N/A"

    if isinstance(value, int):
        return f"{value:,}"

    return f"{value:,.{digits}f}"


def build_markdown(
    summary,
    min_total_rows,
    min_valid_ratio,
    weather_interval_minutes,
    weather_gap_threshold_minutes,
    weather_stale_threshold_minutes,
):
    sensor = summary["sensor"]
    resets = summary["esp32_resets"]
    weather = summary["weather"]
    ml = summary["ml"]

    lines = []

    lines.append(
        "# AirView Data Quality Report V2"
    )
    lines.append("")
    lines.append(
        f"Generated at UTC: "
        f"{summary['generated_at_utc']}"
    )
    lines.append("")

    lines.append(
        "## 1. Sensor data"
    )
    lines.append("")
    lines.append(
        f"- Period: `{sensor['period_start_utc']}` "
        f"→ `{sensor['period_end_utc']}`"
    )
    lines.append(
        f"- Total sensor records: "
        f"**{fmt_number(sensor['total_records'], 0)}**"
    )
    lines.append(
        f"- PMS valid records: "
        f"**{fmt_number(sensor['pms_valid_records'], 0)}** "
        f"({fmt_number(sensor['pms_valid_percent'])}%)"
    )
    lines.append(
        f"- Median sampling interval: "
        f"**{fmt_number(sensor['median_sample_interval_seconds'], 2)} s**"
    )
    lines.append(
        f"- Estimated records/hour from median interval: "
        f"**{fmt_number(sensor['estimated_samples_per_hour'], 1)}**"
    )
    lines.append(
        f"- Mean RSSI: "
        f"**{fmt_number(sensor['avg_rssi_dbm'], 1)} dBm** "
        f"(worst {fmt_number(sensor['worst_rssi_dbm'], 0)}, "
        f"best {fmt_number(sensor['best_rssi_dbm'], 0)})"
    )
    lines.append("")

    lines.append(
        "## 2. Hourly QA"
    )
    lines.append("")
    lines.append(
        f"- Project QA rule: total rows ≥ "
        f"**{min_total_rows}** and PMS valid ratio ≥ "
        f"**{min_valid_ratio * 100:.0f}%**."
    )
    lines.append(
        "- This QA rule is a project rule, "
        "not an official VN_AQI threshold."
    )
    lines.append(
        f"- Complete hourly bins: "
        f"**{sensor['complete_hourly_bins']}**"
    )
    lines.append(
        f"- Valid complete hours: "
        f"**{sensor['valid_complete_hours']}**"
    )
    lines.append(
        f"- Hourly coverage: "
        f"**{fmt_number(sensor['hourly_coverage_percent'])}%**"
    )
    lines.append(
        f"- Latest 12 complete hours valid: "
        f"**{sensor['recent_12_valid_hours']}/"
        f"{sensor['recent_12_complete_hours']}**"
    )
    lines.append(
        f"- Rows/hour (complete hours): avg "
        f"**{fmt_number(sensor['avg_rows_per_complete_hour'], 1)}**, "
        f"min **{fmt_number(sensor['min_rows_per_complete_hour'], 0)}**, "
        f"max **{fmt_number(sensor['max_rows_per_complete_hour'], 0)}**."
    )
    lines.append("")

    lines.append(
        "## 3. ESP32 reset evidence"
    )
    lines.append("")
    lines.append(
        f"- Uptime decreases detected: "
        f"**{resets['count']}**"
    )
    lines.append(
        "- Reset detection order: **`sensor_data.id`** "
        "(database insertion order), not timestamp order."
    )
    lines.append(
        f"- Latest reset event: "
        f"**{resets['latest_reset_utc'] or 'N/A'}**"
    )
    lines.append(
        f"- Resets in latest 24 h of sensor data: "
        f"**{resets['last_24h_count']}**"
    )
    lines.append(
        f"- Resets in latest 7 d of sensor data: "
        f"**{resets['last_7d_count']}**"
    )

    if (
        resets[
            "hours_since_latest_reset"
        ]
        is not None
    ):
        lines.append(
            f"- Hours from latest reset to latest sensor record: "
            f"**{fmt_number(resets['hours_since_latest_reset'], 2)} h**"
        )

    lines.append(
        "- A decrease in `uptime_ms` is evidence that the ESP32 restarted. "
        "This report does not infer whether the cause was power, watchdog, "
        "software, panic, or a manual restart."
    )
    lines.append("")

    if resets["by_day"]:
        lines.append(
            "### Reset count by UTC day"
        )
        lines.append("")
        lines.append(
            "| Date (UTC) | Resets |"
        )
        lines.append(
            "|---|---:|"
        )

        for day, count in sorted(
            resets["by_day"].items()
        ):
            lines.append(
                f"| {day} | {count} |"
            )

        lines.append("")

    lines.append(
        "## 4. Weather data"
    )
    lines.append("")

    if weather["available"]:
        lines.append(
            f"- Period: `{weather['period_start_utc']}` "
            f"→ `{weather['period_end_utc']}`"
        )
        lines.append(
            f"- Current-weather records: "
            f"**{fmt_number(weather['total_records'], 0)}**"
        )
        lines.append(
            f"- Expected cadence: every "
            f"**{weather_interval_minutes} min**."
        )
        lines.append(
            f"- Latest weather fetch: "
            f"**{weather['latest_fetch_utc']}**"
        )
        lines.append(
            f"- Latest weather age relative to latest sensor record: "
            f"**{fmt_number(weather['latest_fetch_age_minutes'])} min**"
        )
        lines.append(
            f"- Current weather status: "
            f"**{weather['current_status'].upper()}** "
            f"(stale threshold "
            f"{weather_stale_threshold_minutes:g} min)."
        )
        lines.append(
            f"- Estimated historical weather coverage: "
            f"**{fmt_number(weather['coverage_percent'])}%**"
        )
        lines.append(
            f"- Historical gaps > "
            f"{weather_gap_threshold_minutes:g} min: "
            f"**{weather['gap_count_over_threshold']}**"
        )
        lines.append(
            f"- Historical longest gap: "
            f"**{fmt_number(weather['longest_gap_minutes'])} min**"
        )
        lines.append(
            f"- Gaps intersecting latest 24 h: "
            f"**{weather['recent_24h_gap_count']}** "
            f"(longest "
            f"{fmt_number(weather['recent_24h_longest_gap_minutes'])} min)"
        )
        lines.append(
            f"- Gaps intersecting latest 7 d: "
            f"**{weather['recent_7d_gap_count']}** "
            f"(longest "
            f"{fmt_number(weather['recent_7d_longest_gap_minutes'])} min)"
        )
        lines.append(
            f"- Estimated missing scheduled fetches, full history: "
            f"**{weather['estimated_missing_fetches']}**"
        )

        forecast = weather["forecast"]

        if forecast["available"]:
            lines.append(
                f"- Forecast records: "
                f"**{fmt_number(forecast['total_records'], 0)}**"
            )
            lines.append(
                f"- Forecast fetch cycles: "
                f"**{forecast['fetch_cycles']}**"
            )
            lines.append(
                f"- Avg forecast rows/cycle: "
                f"**{fmt_number(forecast['avg_records_per_cycle'], 2)}**"
            )
            lines.append(
                f"- Cycles with fewer than 6 forecast rows: "
                f"**{forecast['cycles_below_6_records']}**"
            )

    else:
        lines.append(
            f"- Weather summary unavailable: "
            f"{weather.get('reason', 'unknown')}"
        )

    lines.append("")

    lines.append(
        "## 5. ML dataset readiness"
    )
    lines.append("")

    if ml["available"]:
        lines.append(
            f"- Model A samples: "
            f"**{ml['model_a_samples']}**"
        )
        lines.append(
            f"- Model B samples: "
            f"**{ml['model_b_samples']}**"
        )
        lines.append(
            f"- Model B usable fraction: "
            f"**{fmt_number(ml['model_b_usable_percent'])}%**"
        )
        lines.append(
            f"- Weather-missing ML samples: "
            f"**{ml['weather_missing_samples']}**"
        )
        lines.append(
            f"- ML issue-time range: "
            f"`{ml['first_issue_time_utc']}` "
            f"→ `{ml['last_issue_time_utc']}`"
        )

    else:
        lines.append(
            "- `ml_pm25_hourly.csv` not found. "
            "Run `build_ml_dataset.py` first."
        )

    lines.append("")

    lines.append(
        "## 6. Interpretation"
    )
    lines.append("")
    lines.append(
        "- Use this report to document sensor coverage, "
        "PMS validity, weather availability, reset evidence, "
        "and ML sample usability."
    )
    lines.append(
        "- Do not fill missing weather or invalid PMS values with zero."
    )
    lines.append(
        "- Historical weather gaps remain visible even if the current "
        "weather collector is healthy."
    )
    lines.append(
        "- Reset counts are based on `uptime_ms` decreases in insertion order. "
        "Reset cause requires separate ESP32 reset-reason telemetry."
    )

    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(
        description=(
            "Generate an AirView data quality report "
            "from the IoT SQLite database."
        )
    )

    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
    )

    parser.add_argument(
        "--ml-csv",
        type=Path,
        default=DEFAULT_ML_CSV,
    )

    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
    )

    parser.add_argument(
        "--min-total-rows",
        type=int,
        default=DEFAULT_MIN_TOTAL_ROWS,
    )

    parser.add_argument(
        "--min-valid-ratio",
        type=float,
        default=DEFAULT_MIN_VALID_RATIO,
    )

    parser.add_argument(
        "--weather-interval-minutes",
        type=int,
        default=DEFAULT_WEATHER_INTERVAL_MINUTES,
    )

    parser.add_argument(
        "--weather-gap-threshold-minutes",
        type=float,
        default=DEFAULT_WEATHER_GAP_THRESHOLD_MINUTES,
    )

    parser.add_argument(
        "--weather-stale-threshold-minutes",
        type=float,
        default=DEFAULT_WEATHER_STALE_THRESHOLD_MINUTES,
    )

    args = parser.parse_args()

    db_path = (
        args.db
        .expanduser()
        .resolve()
    )

    ml_csv_path = (
        args.ml_csv
        .expanduser()
        .resolve()
    )

    output_dir = (
        args.out
        .expanduser()
        .resolve()
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    if not db_path.exists():
        raise FileNotFoundError(
            f"Database not found: {db_path}"
        )

    print(
        "[DQ] Creating consistent SQLite snapshot..."
    )

    snapshot_path = create_snapshot(
        db_path
    )

    print(
        f"[DQ] Snapshot: {snapshot_path}"
    )

    conn = None

    try:
        conn = sqlite3.connect(
            snapshot_path
        )

        sensor = calculate_sensor_summary(
            conn,
            min_total_rows=(
                args.min_total_rows
            ),
            min_valid_ratio=(
                args.min_valid_ratio
            ),
        )

        resets = calculate_resets(
            conn
        )

        reset_summary = summarize_resets(
            resets,
            reference_time=(
                sensor["period_end_utc"]
            ),
        )

        weather = (
            calculate_weather_summary(
                conn,
                interval_minutes=(
                    args.weather_interval_minutes
                ),
                gap_threshold_minutes=(
                    args.weather_gap_threshold_minutes
                ),
                stale_threshold_minutes=(
                    args.weather_stale_threshold_minutes
                ),
                reference_time=(
                    sensor["period_end_utc"]
                ),
            )
        )

        ml = calculate_ml_summary(
            ml_csv_path
        )

        summary = {
            "report_version": 2,

            "generated_at_utc":
                datetime.now(timezone.utc).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),

            "project_qa": {
                "min_total_rows_per_hour":
                    args.min_total_rows,

                "min_valid_ratio":
                    args.min_valid_ratio,

                "weather_interval_minutes":
                    args.weather_interval_minutes,

                "weather_gap_threshold_minutes":
                    args.weather_gap_threshold_minutes,

                "weather_stale_threshold_minutes":
                    args.weather_stale_threshold_minutes,
            },

            "sensor": {
                key: value
                for key, value
                in sensor.items()
                if key != "hourly_rows"
            },

            "esp32_resets": {
                key: value
                for key, value
                in reset_summary.items()
                if key != "by_day_rows"
            },

            "weather": {
                key: value
                for key, value
                in weather.items()
                if key != "gaps"
            },

            "ml":
                ml,
        }

        # ----------------------------------------------
        # Machine-readable summary
        # ----------------------------------------------

        summary_path = (
            output_dir
            / "data_quality_summary.json"
        )

        with summary_path.open(
            "w",
            encoding="utf-8",
        ) as file:
            json.dump(
                summary,
                file,
                ensure_ascii=False,
                indent=2,
                default=str,
            )

        # ----------------------------------------------
        # Hourly QA CSV
        # ----------------------------------------------

        hourly_path = (
            output_dir
            / "data_quality_hourly.csv"
        )

        write_csv(
            hourly_path,
            sensor["hourly_rows"],
            [
                "hour_start_utc",
                "total_rows",
                "valid_rows",
                "valid_ratio",
                "valid_percent",
                "pm25_avg",
                "pm10_avg",
                "complete_hour",
                "qa_valid",
                "quality_reason",
            ],
        )

        # ----------------------------------------------
        # Weather gap CSV
        # ----------------------------------------------

        gaps_path = (
            output_dir
            / "data_quality_weather_gaps.csv"
        )

        write_csv(
            gaps_path,
            weather.get(
                "gaps",
                [],
            ),
            [
                "previous_fetched_at_utc",
                "next_fetched_at_utc",
                "gap_minutes",
                "estimated_missing_fetches",
            ],
        )

        # ----------------------------------------------
        # ESP32 reset CSV
        # ----------------------------------------------

        resets_path = (
            output_dir
            / "data_quality_esp32_resets.csv"
        )

        write_csv(
            resets_path,
            resets,
            [
                "record_id",
                "timestamp_utc",
                "previous_uptime_ms",
                "new_uptime_ms",
            ],
        )

        # ----------------------------------------------
        # ESP32 reset-by-day CSV
        # ----------------------------------------------

        resets_by_day_path = (
            output_dir
            / "data_quality_esp32_resets_by_day.csv"
        )

        write_csv(
            resets_by_day_path,
            reset_summary["by_day_rows"],
            [
                "date_utc",
                "reset_count",
            ],
        )

        # ----------------------------------------------
        # Markdown report
        # ----------------------------------------------

        markdown = build_markdown(
            summary,
            min_total_rows=(
                args.min_total_rows
            ),
            min_valid_ratio=(
                args.min_valid_ratio
            ),
            weather_interval_minutes=(
                args.weather_interval_minutes
            ),
            weather_gap_threshold_minutes=(
                args.weather_gap_threshold_minutes
            ),
            weather_stale_threshold_minutes=(
                args.weather_stale_threshold_minutes
            ),
        )

        report_path = (
            output_dir
            / "data_quality_report.md"
        )

        report_path.write_text(
            markdown,
            encoding="utf-8",
        )

        # ----------------------------------------------
        # Console summary
        # ----------------------------------------------

        print()
        print(
            "======================================"
        )
        print(
            " AIRVIEW DATA QUALITY REPORT V2"
        )
        print(
            "======================================"
        )

        print(
            f"Sensor period       : "
            f"{sensor['period_start_utc']} -> "
            f"{sensor['period_end_utc']}"
        )

        print(
            f"Sensor records      : "
            f"{sensor['total_records']}"
        )

        print(
            f"PMS valid           : "
            f"{sensor['pms_valid_percent']:.2f}%"
        )

        print(
            f"Median sample       : "
            f"{sensor['median_sample_interval_seconds']:.2f} s"
            if sensor[
                "median_sample_interval_seconds"
            ] is not None
            else
            "Median sample       : N/A"
        )

        print(
            f"Hourly coverage     : "
            f"{sensor['hourly_coverage_percent']:.2f}%"
        )

        print(
            f"Valid hours         : "
            f"{sensor['valid_complete_hours']}/"
            f"{sensor['complete_hourly_bins']}"
        )

        print(
            f"ESP32 resets        : "
            f"{reset_summary['count']}"
        )

        print(
            f"Reset last 24h      : "
            f"{reset_summary['last_24h_count']}"
        )

        print(
            f"Reset last 7d       : "
            f"{reset_summary['last_7d_count']}"
        )

        print(
            f"Latest reset        : "
            f"{reset_summary['latest_reset_utc'] or 'N/A'}"
        )

        if weather["available"]:
            print(
                f"Weather records     : "
                f"{weather['total_records']}"
            )

            print(
                f"Weather coverage    : "
                f"{weather['coverage_percent']:.2f}%"
                if weather[
                    "coverage_percent"
                ] is not None
                else
                "Weather coverage    : N/A"
            )

            print(
                f"Weather gaps >"
                f"{args.weather_gap_threshold_minutes:g}m : "
                f"{weather['gap_count_over_threshold']}"
            )

            print(
                f"Longest weather gap : "
                f"{weather['longest_gap_minutes']:.1f} min"
            )

            print(
                f"Weather recent      : "
                f"{weather['current_status'].upper()}, "
                f"24h gaps={weather['recent_24h_gap_count']}, "
                f"7d gaps={weather['recent_7d_gap_count']}"
            )

        if ml["available"]:
            print(
                f"ML Model A samples  : "
                f"{ml['model_a_samples']}"
            )

            print(
                f"ML Model B samples  : "
                f"{ml['model_b_samples']}"
            )

            print(
                f"Model B usable      : "
                f"{ml['model_b_usable_percent']:.2f}%"
            )

        print()
        print(
            f"Output directory    : "
            f"{output_dir}"
        )

        print(
            "- data_quality_report.md"
        )
        print(
            "- data_quality_summary.json"
        )
        print(
            "- data_quality_hourly.csv"
        )
        print(
            "- data_quality_weather_gaps.csv"
        )
        print(
            "- data_quality_esp32_resets.csv"
        )
        print(
            "- data_quality_esp32_resets_by_day.csv"
        )

        print()
        print(
            "Raw environment.db was not modified."
        )

    finally:
        if conn is not None:
            conn.close()

        try:
            snapshot_path.unlink(
                missing_ok=True
            )
        except OSError:
            pass


if __name__ == "__main__":
    main()
