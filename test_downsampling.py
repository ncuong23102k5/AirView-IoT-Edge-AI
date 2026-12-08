from app import app

client = app.test_client()

tests = [
    (1, 60, 61),
    (6, 300, 73),
    (24, 900, 97),
]

for hours, expected_bucket, max_points in tests:

    response = client.get(
        f"/api/history?hours={hours}"
    )

    assert response.status_code == 200

    data = response.get_json()

    assert data["bucket_seconds"] == expected_bucket

    assert data["count"] <= max_points

    assert data["raw_count"] >= data["count"]

    print(
        f"{hours}h: "
        f"raw={data['raw_count']} "
        f"points={data['count']}"
    )

print("TEST OK")
