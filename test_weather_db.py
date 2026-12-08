import sqlite3

conn = sqlite3.connect("environment.db")
cursor = conn.cursor()

cursor.execute(
    "SELECT COUNT(*) FROM weather_current"
)
current_count = cursor.fetchone()[0]

cursor.execute(
    "SELECT COUNT(*) FROM weather_forecast"
)
forecast_count = cursor.fetchone()[0]

print("weather_current :", current_count)
print("weather_forecast:", forecast_count)

conn.close()
