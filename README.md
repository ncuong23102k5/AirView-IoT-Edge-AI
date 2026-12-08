# AirView — IoT Environmental Monitoring with Edge AI

AirView is an interdisciplinary engineering project that
combines embedded systems, IoT communication, environmental
monitoring, web development and machine learning.

The system collects environmental measurements using an ESP32
sensor node, processes data on a Raspberry Pi and provides
a web dashboard with hourly PM2.5 forecasts.

The original prototype was deployed at Phenikaa University,
Vietnam.

## Features

- Real-time environmental monitoring
- PM1.0, PM2.5 and PM10 measurements
- Temperature, humidity, pressure and light monitoring
- Rain detection
- MQTT-based telemetry
- SQLite data storage
- Open-Meteo weather integration
- Air Quality Index calculation
- Historical data visualization and downsampling
- Hourly PM2.5 forecasting on Raspberry Pi
- Data quality assessment
- Model benchmarking and manual retraining
- Automated services using systemd

## System Architecture

```mermaid
flowchart TD
    A[Environmental Sensors] --> B[ESP32]
    B -->|Wi-Fi / MQTT| C[Mosquitto Broker]
    C --> D[Python MQTT Receiver]
    D --> E[(SQLite Database)]
    F[Open-Meteo API] --> G[Weather Service]
    G --> E
    E --> H[Dataset Builder]
    H --> I[Model Training and Benchmark]
    I --> J[Random Forest Model]
    E --> K[Edge Inference]
    J --> K
    K --> L[Prediction JSON]
    E --> M[Flask Backend]
    L --> M
    M --> N[Web Dashboard]
```

## Hardware

| Component | Function |
|---|---|
| ESP32 | Sensor acquisition and MQTT communication |
| Raspberry Pi 3 | Gateway, data processing and Edge AI |
| PMS7003 | Particulate matter measurements |
| AHT20 | Temperature and humidity |
| BMP280 | Atmospheric pressure |
| BH1750 | Light intensity |
| Rain sensor | Rain detection |

## Technology Stack

- C++ and Arduino
- Python
- MQTT and Mosquitto
- SQLite
- Flask and Gunicorn
- HTML, CSS and JavaScript
- NumPy, Pandas and Scikit-learn
- Open-Meteo API
- Linux and systemd

## Repository Structure

- `firmware/`: Public ESP32 firmware
- `templates/`: Web dashboard
- `database/`: SQLite database schema
- `deployment/`: Systemd service templates
- `docs/`: Technical documentation
- `app.py`: Flask backend
- `mqtt_receiver.py`: MQTT data acquisition
- `weather_service.py`: Weather data collection
- `aqi_service.py`: Air quality calculations
- `build_ml_dataset.py`: Hourly dataset construction
- `benchmark_pm25_models.py`: Model evaluation
- `prepare_edge_model.py`: Experimental model training
- `edge_predict_pm25.py`: Edge inference
- `data_quality_report.py`: Data quality assessment
- `test_*.py`: Functional test scripts

## Edge AI Methodology

The system predicts the hourly mean PM2.5 concentration
for the next target hour.

Three forecasting approaches are evaluated:

1. Persistence: uses the latest completed hourly mean.
2. Random Forest A: uses sensor-based features.
3. Random Forest B: combines sensor features and historical
   weather forecasts available at prediction time.

Hourly data quality checks include:

- At least 480 sensor records per hour.
- At least 90% valid sensor records.

Random Forest configuration:

- Number of trees: 200
- Maximum depth: 8
- Random seed: 42

## Benchmark Results

Reference dataset collected from September to December 2026.

Evaluation uses a chronological 80/20 holdout with a common
test set of 362 samples.

| Model | MAE | RMSE | R2 |
|---|---:|---:|---:|
| Persistence | 8.579 | 12.996 | 0.9184 |
| Random Forest A | 11.243 | 18.848 | 0.8284 |
| Random Forest B | 11.456 | 19.124 | 0.8234 |

MAE and RMSE are expressed in micrograms per cubic meter.

Persistence remains the operational forecasting method.
Random Forest B is retained as an experimental Edge AI model.

These results describe the reference dataset and do not
guarantee performance at other monitoring locations.

## Installation

The reference environment uses Python 3.13.5 on Raspberry Pi.

Install Python, its virtual environment support,
SQLite and Mosquitto before proceeding.

From the repository directory:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt

mkdir -p edge_ai_results data_quality_results

# For a new installation only:
sqlite3 -bail environment.db < database/schema.sql

cp .env.example .env
```

Edit `.env` to match your MQTT and weather configuration.

The original dashboard uses Vietnamese labels, Vietnam time
and Phenikaa University branding.

## ESP32 Setup

See `firmware/AirView_ESP32/README.md`.

Create a local `secrets.h` from `secrets.example.h` and
configure your Wi-Fi network and MQTT broker.

The private research firmware is not included.

## Systemd Deployment

Generate deployment files as a normal Linux user:

```bash
python3 deployment/render_systemd.py
```

The generated files are placed in `deployment/rendered/`.

Review the generated configuration before installing it.

Installation should only be performed on the intended
deployment machine, not over an existing AirView system
without reviewing its configuration.

## Model Training

After collecting sufficient sensor and weather data:

```bash
source .venv/bin/activate

python build_ml_dataset.py
python benchmark_pm25_models.py
python prepare_edge_model.py
```

Run inference when recent, valid input data is available:

```bash
python edge_predict_pm25.py
```

The Edge AI timer requires a trained experimental model.
Training is performed manually; automatic model promotion
is not enabled.

## Validation

The public backend was tested using isolated databases
and the existing Raspberry Pi Python environment.

Completed validation includes:

- SQLite schema initialization and integrity checks
- Dashboard with empty and populated databases
- Five functional Python tests
- Six HTTP endpoint checks
- MQTT communication with an isolated broker
- Legacy firmware payload compatibility
- Dataset generation and benchmark reproduction
- Random Forest model training
- Independent Edge AI inference

Fresh installation on another device and compilation of
the public ESP32 firmware remain to be verified.

## Security and Data Privacy

Wi-Fi credentials, private configuration, operational
databases and trained model files are excluded.

The reference MQTT receiver does not configure MQTT
authentication or TLS. Use a trusted, isolated network
and do not expose the MQTT port directly to the internet.

The original research datasets are not included.
The benchmark results are provided for documentation.

## Project Status

Academic prototype for environmental monitoring and
experimental Edge AI forecasting.

AirView is not a regulatory-grade air quality measurement
system.
