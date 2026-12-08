from app import app

client = app.test_client()

response = client.get("/api/history?hours=1")

assert response.status_code == 200

data = response.get_json()

assert "timestamps" in data
assert "pm25" in data
assert "temperature" in data
assert "humidity" in data
assert "pressure" in data

print("TEST OK")
