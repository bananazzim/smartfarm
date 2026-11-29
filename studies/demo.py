"""DEMO 예시 CSV. 실측이 아니며, DEMO 프로젝트로만 저장·표시한다(실측 분석과 섞이지 않음)."""
import io
import csv

import numpy as np
import pandas as pd

DEMO_FILENAME = "DEMO_예시_온습도_5분.csv"
DEMO_DIMENSIONS = {"length_m": 24, "width_m": 7, "height_m": 3.5, "shape": "single"}
# DEMO 예시 좌표(실측 아님). 1주차 현장처럼 양 끝 센서가 서로 대각선 방향 끝에 있고 중앙 센서가 그 사이에 있는 배치를 흉내 낸다.
# 실제 1주차 좌표는 확인되지 않았으므로 여기 숫자를 실측값으로 쓰지 않는다.
_POINTS = (
    ("DEMO-A", 3.0, 1.5, 1.0, 0.35, 1.8),
    ("DEMO-B", 12.0, 3.5, 1.3, 0.0, 0.0),
    ("DEMO-C", 21.0, 5.5, 1.6, -0.25, -1.4),
)


def demo_csv_text(days=3, seed=20261117):
    """고정 시드로 만든 3일치 5분 간격 DEMO 데이터(한국어 측정일시 형식)."""
    rng = np.random.default_rng(seed)
    stamps = pd.date_range("2026-11-17 00:00", periods=days * 288, freq="5min")
    hour = stamps.hour.to_numpy() + stamps.minute.to_numpy() / 60
    daily = np.sin((hour - 9) * np.pi / 12)
    sun = np.clip(np.sin((hour - 7) * np.pi / 10), 0, None)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["측정일시", "온실ID", "센서ID", "온도(°C)", "습도(%)", "X좌표(m)", "Y좌표(m)", "Z좌표(m)"])
    for index, stamp in enumerate(stamps):
        for sensor, x, y, z, temp_gain, hum_gain in _POINTS:
            temperature = 16 + 6 * daily[index] + temp_gain * 3 * sun[index] + rng.normal(0, 0.15)
            humidity = 72 - 14 * daily[index] + hum_gain * 3 * sun[index] + rng.normal(0, 0.6)
            writer.writerow([f"{stamp:%Y-%m-%d %H:%M}", "Null", sensor, f"{temperature:.1f}", f"{min(100, max(0, humidity)):.1f}", x, y, z])
    return buffer.getvalue()
