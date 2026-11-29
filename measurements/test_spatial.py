import json
import math
import tempfile
from io import StringIO
from pathlib import Path

import numpy as np
import pandas as pd
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from measurements.field_csv import read_field_file, read_field_text
from measurements.spatial import align_sensors, analyze, detect_center, timeseries_table

HEADER = "날짜,시간,센서,위치,온도(°C),습도(%)"
LOCATIONS = {"C": "배지 위 30cm / 온실 중앙", "A": "온실 끝", "B": "물통 쪽"}
REAL_WEEK1 = Path(settings.BASE_DIR) / "data" / "field" / "GSO_온습도_5분_1주차.csv"


def field_csv(rows, title="1주차"):
    lines = [title, HEADER]
    for date, time, sensor, temperature, humidity in rows:
        lines.append(f"{date},{time},{sensor},{LOCATIONS[sensor]},{temperature},{humidity}")
    return "\n".join(lines) + "\n"


def frame_from(rows):
    frame, _ = read_field_text(field_csv(rows))
    return frame


def hourly_row(result, variable, hour):
    table = result["variables"][variable]["hourly"]
    return table.loc[table["시간대"] == hour].iloc[0]


class FieldCsvReaderTests(SimpleTestCase):
    def test_reads_title_row_split_date_time_and_repeated_headers(self):
        text = "\n".join([
            "1주차",
            HEADER,
            "2026-11-17,17:00,센서1,온실 끝,15.0,67.0",
            "2026-11-17,17:00,센서2,온실 중앙,14.0,",
            "2주차,,,,,",
            HEADER,
            "2026-11-17,17:05,센서1,온실 끝,abc,66.0",
            "잘못된날짜,17:10,센서1,온실 끝,15.0,66.0",
        ])
        frame, report = read_field_text(text)
        self.assertEqual(len(frame), 3)
        self.assertEqual(frame.loc[0, "timestamp"], pd.Timestamp("2026-11-17 17:00"))
        self.assertTrue(math.isnan(frame.loc[1, "humidity"]))
        self.assertTrue(math.isnan(frame.loc[2, "temperature"]))
        self.assertEqual(report.blank_values, {"temperature": 0, "humidity": 1})
        self.assertEqual(report.non_numeric_values, {"temperature": 1, "humidity": 0})
        self.assertEqual(report.bad_timestamp_rows, 1)
        self.assertEqual(set(frame["source"]), {"measured"})

    def test_reads_cp949_file_and_rejects_xlsx(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "week.csv"
            path.write_bytes(field_csv([("2026-11-17", "17:00", "A", 15, 67)]).encode("cp949"))
            frame, report = read_field_file(path)
            self.assertEqual(report.encoding, "cp949")
            self.assertEqual(frame.loc[0, "sensor"], "A")
            with self.assertRaisesMessage(ValueError, "xlsx"):
                read_field_file(Path(folder) / "week.xlsx")

    def test_missing_header_is_rejected(self):
        with self.assertRaisesMessage(ValueError, "헤더"):
            read_field_text("1주차\n2026-11-17,17:00,A,x,1,2\n")


class SpatialEngineTests(SimpleTestCase):
    def test_hand_computed_rmse_mae_bias_and_counts(self):
        rows = [
            ("2026-11-17", "00:00", "C", 10, 60), ("2026-11-17", "00:00", "A", 12, 60), ("2026-11-17", "00:00", "B", 14, 60),
            ("2026-11-17", "00:05", "C", 11, 70), ("2026-11-17", "00:05", "A", 11, 64), ("2026-11-17", "00:05", "B", 11, 64),
        ]
        result = analyze(frame_from(rows), center="C")
        temperature = hourly_row(result, "temperature", 0)
        # 00:00: 3점평균 12 → 편차 -2, 나머지평균 13 → 편차 -3 / 00:05: 편차 0
        self.assertEqual(temperature["관측수_n"], 2)
        self.assertAlmostEqual(temperature["RMSE_중앙vs3점평균(°C)"], math.sqrt(2))
        self.assertAlmostEqual(temperature["MAE_중앙vs3점평균(°C)"], 1.0)
        self.assertAlmostEqual(temperature["평균편차_중앙-3점평균(°C)"], -1.0)
        self.assertAlmostEqual(temperature["RMSE_중앙vs나머지2점평균(°C)"], math.sqrt(4.5))
        self.assertAlmostEqual(temperature["MAE_중앙vs나머지2점평균(°C)"], 1.5)
        self.assertAlmostEqual(temperature["최대절대편차_중앙-나머지2점평균(°C)"], 3.0)
        humidity = hourly_row(result, "humidity", 0)
        # 습도는 별도로 계산: 00:00 편차 0, 00:05 → 3점평균 66, 편차 4 / 나머지평균 64, 편차 6
        self.assertAlmostEqual(humidity["RMSE_중앙vs3점평균(%)"], math.sqrt(8))
        self.assertAlmostEqual(humidity["RMSE_중앙vs나머지2점평균(%)"], math.sqrt(18))
        self.assertEqual(hourly_row(result, "temperature", 5)["관측수_n"], 0)
        self.assertTrue(math.isnan(hourly_row(result, "temperature", 5)["RMSE_중앙vs3점평균(°C)"]))

    def test_center_vs_all_is_two_thirds_of_center_vs_others(self):
        rng = np.random.default_rng(1)
        rows = []
        for minute in range(0, 24 * 60, 5):
            stamp = f"{minute // 60:02d}:{minute % 60:02d}"
            for sensor in "CAB":
                rows.append(("2026-11-18", stamp, sensor, round(rng.normal(15, 2), 1), round(rng.normal(70, 5), 1)))
        result = analyze(frame_from(rows), center="C")
        for variable, unit in (("temperature", "°C"), ("humidity", "%")):
            data = result["variables"][variable]
            self.assertLess(data["identity_max_error"], 1e-9)
            overall = data["hourly"].iloc[-1]
            self.assertEqual(overall["시간대"], "전체")
            self.assertAlmostEqual(overall[f"RMSE_중앙vs3점평균({unit})"], overall[f"RMSE_중앙vs나머지2점평균({unit})"] * 2 / 3)

    def test_missing_values_are_excluded_per_variable_without_interpolation(self):
        rows = [
            ("2026-11-17", "00:00", "C", 10, 60), ("2026-11-17", "00:00", "A", 10, ""), ("2026-11-17", "00:00", "B", 10, 60),
            ("2026-11-17", "00:05", "C", 10, 60), ("2026-11-17", "00:05", "A", 10, 60),
            ("2026-11-17", "00:10", "C", 10, 60), ("2026-11-17", "00:10", "A", 10, 60), ("2026-11-17", "00:10", "B", 10, 60),
        ]
        result = analyze(frame_from(rows), center="C")
        self.assertEqual(result["variables"]["temperature"]["complete_slots"], 2)
        self.assertEqual(result["variables"]["humidity"]["complete_slots"], 1)
        row = hourly_row(result, "humidity", 0)
        self.assertEqual((row["기대_슬롯수"], row["관측수_n"], row["제외_슬롯수"]), (3, 1, 2))
        missing = result["aligned"].missing.set_index("센서")
        self.assertEqual(missing.loc["B", "행_없는_슬롯수"], 1)
        self.assertEqual(missing.loc["A", "상대습도_결측"], 1)
        table = timeseries_table(result, "temperature")
        self.assertEqual(list(table["분석포함"]), ["포함", "제외(결측)", "포함"])
        self.assertTrue(math.isnan(table.loc[1, "B(°C)"]))

    def test_rejects_sample_data_and_mixed_locations(self):
        frame = frame_from([("2026-11-17", "00:00", s, 10, 60) for s in "CAB"])
        demo = frame.copy()
        demo.loc[0, "source"] = "demo"
        with self.assertRaisesMessage(ValueError, "실측(measured) 데이터만"):
            analyze(demo, center="C")
        moved = frame.copy()
        extra = moved.iloc[[1]].copy()
        extra["timestamp"] = pd.Timestamp("2026-11-24 10:00")
        extra["location"] = "새 위치"
        with self.assertRaisesMessage(ValueError, "설치 위치가 기간 중 바뀌었습니다"):
            analyze(pd.concat([moved, extra], ignore_index=True), center="C")

    def test_off_grid_and_duplicate_rows_are_reported(self):
        rows = [("2026-11-17", "00:00", s, 10, 60) for s in "CAB"] + [("2026-11-17", "00:02", "A", 12, 60)]
        aligned = align_sensors(frame_from(rows), ["C", "A", "B"])
        self.assertEqual(aligned.values["temperature"].loc[pd.Timestamp("2026-11-17 00:00"), "A"], 11)
        self.assertEqual(aligned.missing.set_index("센서").loc["A", "중복행수"], 1)
        self.assertEqual(aligned.missing.set_index("센서").loc["A", "값충돌_중복수"], 1)
        self.assertTrue(any("내림 처리" in note for note in aligned.notes))

    def test_detect_center_and_period_filter(self):
        frame = frame_from([("2026-11-17", t, s, 10, 60) for t in ("00:00", "00:05", "00:10") for s in "CAB"])
        self.assertEqual(detect_center(frame), "C")
        result = analyze(frame, center="C", start="2026-11-17 00:05")
        self.assertEqual(len(result["aligned"].slots), 2)


class AnalyzeSpatialCommandTests(SimpleTestCase):
    def test_command_writes_csv_outputs_marked_as_measured(self):
        rows = [("2026-11-17", t, s, v, 60 + v) for t, base in (("00:00", 10), ("00:05", 11)) for s, v in zip("CAB", (base, base + 1, base + 2))]
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "week1.csv"
            source.write_text(field_csv(rows), encoding="utf-8-sig")
            out = Path(folder) / "out"
            stdout = StringIO()
            call_command("analyze_spatial", str(source), "--out", str(out), stdout=stdout)
            expected = {"hourly_temperature.csv", "hourly_humidity.csv", "timeseries_temperature.csv", "timeseries_humidity.csv", "pairwise_hourly.csv", "missing_summary.csv", "run_info.json", "run_info.txt"}
            self.assertEqual({path.name for path in out.iterdir()}, expected)
            info = json.loads((out / "run_info.json").read_text(encoding="utf-8"))
            self.assertEqual(info["data_kind"], "실측 CSV")
            self.assertFalse(info["sample_data_used"])
            self.assertEqual(info["center"], "C")
            hourly = pd.read_csv(out / "hourly_temperature.csv", encoding="utf-8-sig")
            self.assertEqual(int(hourly.loc[0, "관측수_n"]), 2)
            self.assertAlmostEqual(hourly.loc[0, "RMSE_중앙vs3점평균(°C)"], 1.0)
            self.assertIn("샘플 데이터 사용 안 함", stdout.getvalue())

    def test_command_requires_center_when_not_detectable(self):
        text = "1주차\n" + HEADER + "\n2026-11-17,00:00,X,끝,1,2\n2026-11-17,00:00,Y,끝,1,2\n2026-11-17,00:00,Z,끝,1,2\n"
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "week.csv"
            source.write_text(text, encoding="utf-8")
            with self.assertRaisesMessage(CommandError, "--center"):
                call_command("analyze_spatial", str(source), "--out", str(Path(folder) / "out"), stdout=StringIO())


class RealWeek1DataTests(SimpleTestCase):
    """저장소에 포함한 1주차 실측 CSV로 계산이 재현되는지 확인한다."""

    def setUp(self):
        if not REAL_WEEK1.exists():
            self.skipTest("1주차 실측 CSV가 없습니다.")
        frame, self.report = read_field_file(REAL_WEEK1)
        self.result = analyze(frame, center=detect_center(frame))

    def test_real_file_is_complete_and_uses_center_sensor(self):
        self.assertEqual(self.report.data_rows, 2496)
        self.assertEqual(self.result["center"], "센서2")
        self.assertEqual(self.result["others"], ["센서1", "센서3"])
        for variable in ("temperature", "humidity"):
            self.assertEqual(self.result["variables"][variable]["complete_slots"], 832)
            self.assertEqual(self.result["variables"][variable]["excluded_slots"], 0)

    def test_real_file_values_match_independent_calculation(self):
        # 별도 PowerShell 스크립트로 계산한 값과 비교(소수 셋째 자리).
        temperature = hourly_row(self.result, "temperature", 0)
        self.assertAlmostEqual(temperature["RMSE_중앙vs3점평균(°C)"], 0.567, places=3)
        self.assertAlmostEqual(temperature["MAE_중앙vs3점평균(°C)"], 0.481, places=3)
        self.assertAlmostEqual(temperature["RMSE_중앙vs나머지2점평균(°C)"], 0.850, places=3)
        humidity = hourly_row(self.result, "humidity", 14)
        self.assertEqual(humidity["관측수_n"], 28)
        self.assertAlmostEqual(humidity["RMSE_중앙vs3점평균(%)"], 2.440, places=3)
        self.assertAlmostEqual(humidity["RMSE_중앙vs나머지2점평균(%)"], 3.660, places=3)
