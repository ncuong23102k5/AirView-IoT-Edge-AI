CREATE TABLE sensor_data (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    device_id TEXT NOT NULL,
    temperature REAL,
    humidity REAL,
    pressure REAL,
    light REAL,
    pm1 INTEGER,
    pm25 INTEGER,
    pm10 INTEGER,
    rain INTEGER,
    pms_valid INTEGER,
    wifi_rssi INTEGER,
    uptime_ms INTEGER
, boot_id TEXT, sample_seq INTEGER, sample_uptime_ms INTEGER, device_timestamp_utc TEXT);
CREATE TABLE weather_current (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fetched_at_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    weather_time TEXT,
    temperature REAL,
    humidity REAL,
    surface_pressure REAL,
    precipitation REAL,
    rain REAL,
    cloud_cover REAL,
    wind_speed REAL,
    weather_code INTEGER
);
CREATE TABLE weather_forecast (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fetched_at_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    forecast_time TEXT NOT NULL,
    temperature REAL,
    humidity REAL,
    surface_pressure REAL,
    rain_probability REAL,
    precipitation REAL,
    cloud_cover REAL,
    wind_speed REAL,
    weather_code INTEGER
);
CREATE INDEX idx_sensor_datetime
            ON sensor_data(datetime(timestamp_utc))
        ;
