#!/usr/bin/env python3
"""Read-only compatibility check for AirView's new live template.

Run on the Pi inside /home/c/environment-iot:
    .venv/bin/python check_airview_live.py

Does not write to SQLite, change services, or replace templates.
"""
from __future__ import annotations

import argparse
import json
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

BUILD = 'phenikaa-live-glass-v1'
MAX_BYTES = 4 * 1024 * 1024


class PageInfo(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.build = ''
        self.forecast_parts: list[str] = []
        self.in_forecast = False
        self.forecast_found = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        if tag == 'meta' and attr.get('name') == 'airview-build':
            self.build = attr.get('content') or ''
        if tag == 'script' and attr.get('id') == 'forecastData':
            self.forecast_found = self.in_forecast = True

    def handle_endtag(self, tag: str) -> None:
        if tag == 'script':
            self.in_forecast = False

    def handle_data(self, data: str) -> None:
        if self.in_forecast:
            self.forecast_parts.append(data)

    def forecast(self) -> list:
        if not self.forecast_found:
            raise ValueError('Trang hiện tại thiếu script id="forecastData". Cần đối chiếu app.py/index.html trước.')
        value = json.loads(''.join(self.forecast_parts))
        if not isinstance(value, list):
            raise ValueError('forecastData phải là một danh sách JSON.')
        return value


def get(url: str) -> str:
    request = Request(url, headers={'Cache-Control': 'no-cache', 'User-Agent': 'AirView-ReadOnly-Check/1'})
    with urlopen(request, timeout=12) as response:
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError('Phản hồi vượt giới hạn kiểm tra 4 MiB.')
        return body.decode('utf-8')


def validate_latest(data: object) -> list[str]:
    if not isinstance(data, dict) or 'sensor' not in data or 'weather' not in data:
        raise ValueError('/api/latest cần trả object có sensor và weather.')
    warnings = []
    for key, required in [
        ('sensor', {'timestamp_utc', 'temperature', 'humidity', 'pressure', 'light', 'pm25', 'pms_valid'}),
        ('weather', {'fetched_at_utc', 'weather_code', 'temperature', 'humidity', 'surface_pressure', 'wind_speed'}),
    ]:
        value = data[key]
        if value is None:
            warnings.append(f'{key} đang null; giao diện sẽ báo chưa có dữ liệu, không tạo số liệu giả.')
        elif not isinstance(value, dict):
            raise ValueError(f'{key} phải là object hoặc null.')
        elif missing := required - value.keys():
            raise ValueError(f'{key} thiếu trường: {", ".join(sorted(missing))}.')
    return warnings


def validate_history(data: object) -> int:
    if not isinstance(data, dict) or not isinstance(data.get('timestamps'), list):
        raise ValueError('/api/history thiếu mảng timestamps.')
    count = len(data['timestamps'])
    for key in ('temperature', 'humidity', 'pressure', 'pm25'):
        values = data.get(key)
        if not isinstance(values, list) or len(values) != count:
            raise ValueError(f'Mảng {key} phải có cùng số phần tử với timestamps.')
    return count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--template', type=Path, default=Path('templates/index.html'))
    parser.add_argument('--url', default='http://127.0.0.1:5000', help='Địa chỉ dashboard nội bộ, mặc định cổng 5000.')
    args = parser.parse_args(argv)
    parsed = urlparse(args.url)
    if parsed.scheme not in ('http', 'https') or parsed.hostname not in ('127.0.0.1', 'localhost', '::1'):
        parser.error('--url chỉ chấp nhận địa chỉ loopback trên chính Pi.')
    base = args.url.rstrip('/')
    failures = []
    warnings = []

    def run(label, action):
        try:
            detail = action()
            print(f'[OK] {label}' + (f': {detail}' if detail else ''))
        except (OSError, ValueError, TypeError, HTTPError, URLError, ImportError) as error:
            failures.append(label)
            print(f'[FAIL] {label}: {error}')
        except Exception as error:
            failures.append(label)
            print(f'[FAIL] {label}: {type(error).__name__}: {error}')

    def template_check():
        from jinja2 import Environment, select_autoescape
        source = args.template.read_text(encoding='utf-8')
        info = PageInfo()
        info.feed(source)
        if info.build != BUILD:
            raise ValueError(f'Sai bản HTML. Cần airview-build={BUILD}, hiện nhận {info.build!r}.')
        if 'DASHBOARD_DEMO_B64' in source or 'window.fetch=' in source or 'window.fetch =' in source:
            raise ValueError('Phát hiện mã mô phỏng, không dùng làm giao diện thật.')
        env = Environment(autoescape=select_autoescape(['html']))
        rendered = env.from_string(source).render(forecast=[])
        output = PageInfo()
        output.feed(rendered)
        if output.forecast() != []:
            raise ValueError('Khối forecast không render đúng.')
        return f'{args.template} · Jinja OK · {BUILD}'

    def health_check():
        data = json.loads(get(base + '/api/health'))
        if not isinstance(data, dict) or data.get('status') != 'ok':
            raise ValueError(f'Health chưa sẵn sàng: {data!r}')
        return f'sensor_records={data.get("sensor_records")} · weather_records={data.get("weather_records")}'

    def latest_check():
        data = json.loads(get(base + '/api/latest'))
        warnings.extend(validate_latest(data))
        s = data.get('sensor') or {}
        return f'device={s.get("device_id", "chưa có")} · nhận UTC={s.get("timestamp_utc", "chưa có")}'

    def history_check():
        count = validate_history(json.loads(get(base + '/api/history?hours=1')))
        if not count:
            warnings.append('Lịch sử 1 giờ đang rỗng; đây không phải lỗi template.')
        return f'{count} điểm, các mảng cùng độ dài'

    def forecast_check():
        page = PageInfo()
        page.feed(get(base + '/'))
        rows = page.forecast()
        if not rows:
            warnings.append('Forecast đang rỗng; kiểm tra Weather service nếu cần dự báo.')
        for row in rows:
            if not isinstance(row, dict) or 'forecast_time' not in row:
                raise ValueError('Mỗi dự báo cần object có forecast_time.')
        return f'{len(rows)} bản ghi trong forecastData của trang Flask'

    run('File giao diện mới', template_check)
    run('/api/health', health_check)
    run('/api/latest', latest_check)
    run('/api/history?hours=1', history_check)
    run('Dự báo nhúng trong /', forecast_check)
    for warning in warnings:
        print('[LƯU Ý] ' + warning)
    print()
    if failures:
        print('CHƯA THAY FILE. Hãy kiểm tra các dòng [FAIL] ở trên.')
        return 1
    print('KIỂM TRA TƯƠNG THÍCH: OK. Có thể sao lưu rồi thay template.')
    print('Đây không phải phép kiểm tra cảm biến, broker MQTT hoặc hiệu năng Safari.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
