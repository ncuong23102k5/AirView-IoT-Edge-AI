from app import app

client = app.test_client()

response = client.get("/")

assert response.status_code == 200
assert b"Environment Monitoring" in response.data

print("TEST OK")
