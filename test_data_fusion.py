from data_fusion import export_fused_csv

result = export_fused_csv()

assert result["total_sensor_rows"] >= 1
assert result["matched_rows"] >= 1

print("TEST OK")
print(result)
