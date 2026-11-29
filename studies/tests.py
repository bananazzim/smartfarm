import csv
import io
import math
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from greenhouses.models import Greenhouse
from measurements.models import Measurement
from sensors.models import Sensor

from .analysis import run
from .dataset import parse_text
from .models import AnalysisProject, ProjectSensor

FIELD_FILE = Path(settings.BASE_DIR) / "data" / "field" / "GSO_온습도_5분_1주차.csv"
WEEK1_OUTPUT = Path(settings.BASE_DIR) / "analysis_output" / "week1"


def korean_csv(rows, header="측정일시,온실ID,센서ID,온도(°C),습도(%),X좌표(m),Y좌표(m),Z좌표(m)"):
    return header + "\n" + "\n".join(",".join(str(v) for v in row) for row in rows) + "\n"


def synthetic_rows(days=3, start_day=17, positions=None, offsets=(0.0, 0.6, -0.3)):
    """3 sensors, 5-min, every hour; centre S2 differs from the mean by a known hour-dependent amount."""
    positions = positions or {"S1": (3, 4, 1.0), "S2": (15, 4, 1.3), "S3": (27, 4, 1.6)}
    rows = []
    for day in range(days):
        for hour in range(24):
            for minute in range(0, 60, 5):
                stamp = f"2026-11-{start_day + day:02d} {hour:02d}:{minute:02d}"
                base_t, base_h = 15 + hour * 0.1, 70 - hour * 0.2
                for index, sensor in enumerate(("S1", "S2", "S3")):
                    bump = (1.5 if sensor == "S2" and hour == 13 else 0.0)
                    x, y, z = positions[sensor]
                    rows.append([stamp, "Null", sensor, round(base_t + offsets[index] + bump, 3), round(base_h - offsets[index] * 2, 3), x, y, z])
    return rows


class FlowMixin:
    def upload(self, text, name="test.csv"):
        return self.client.post(reverse("studies:upload"), {"file": SimpleUploadedFile(name, text.encode("utf-8"), content_type="text/csv")})

    def complete_project(self, text, *, name="테스트 분석", center="S2", dims=("30", "8", "4"), shape="single", confirm=True, extra=None, decision="manual"):
        response = self.upload(text)
        self.assertEqual(response.status_code, 302, getattr(response, "content", b"")[:500])
        project = AnalysisProject.objects.latest("id")
        self.client.post(reverse("studies:name", args=[project.pk]), {"name": name})
        self.client.post(reverse("studies:greenhouse", args=[project.pk]), {"length_m": dims[0], "width_m": dims[1], "height_m": dims[2], "shape": shape})
        page = self.client.get(reverse("studies:sensors", args=[project.pk]))
        payload = {"center": center, "center_decision": decision}
        for row in page.context["rows"]:
            for axis in "xyz":
                value = row[axis]
                payload[f"{axis}_{row['index']}"] = "" if value is None else str(value)
            payload[f"include_{row['index']}"] = "on"
        if confirm:
            payload["confirm"] = "on"
        payload.update(extra or {})
        response = self.client.post(reverse("studies:sensors", args=[project.pk]), payload)
        project.refresh_from_db()
        return project, response


class IndependentReferenceMixin:
    @staticmethod
    def reference_hourly(path, center, others, variable_index, include_center=False, bin_minutes=60):
        """Plain csv/math recomputation from the raw field file (no project code).

        include_center=False: 4.12 core (centre − mean of the others). True: 4.11 legacy (centre − mean incl. centre).
        """
        slots = defaultdict(dict)
        with open(path, encoding="utf-8-sig") as handle:
            for row in csv.reader(handle):
                if len(row) < 6 or not row[0][:4].isdigit():
                    continue
                slots[f"{row[0]} {row[1]}"][row[2]] = float(row[4 + variable_index])
        diffs = defaultdict(list)
        group = [center, *others]
        for stamp, values in slots.items():
            if not all(sensor in values for sensor in group):
                continue
            pool = group if include_center else others
            mean = sum(values[s] for s in pool) / len(pool)
            key = (int(stamp[11:13]) * 60 + int(stamp[14:16])) // bin_minutes
            diffs[key].append(values[center] - mean)
            diffs["all"].append(values[center] - mean)
        return {key: (math.sqrt(sum(d * d for d in v) / len(v)), sum(abs(d) for d in v) / len(v), len(v)) for key, v in diffs.items()}


class RealWeek1FlowTests(FlowMixin, IndependentReferenceMixin, TestCase):
    def setUp(self):
        if not FIELD_FILE.exists():
            self.skipTest("week-1 field CSV is not available")
        self.text = FIELD_FILE.read_text(encoding="utf-8-sig")

    def test_full_flow_matches_independent_computation_and_saved_week1_output(self):
        response = self.upload(self.text, name=FIELD_FILE.name)
        self.assertEqual(response.status_code, 302)
        project = AnalysisProject.objects.get()
        self.assertRedirects(response, reverse("studies:name", args=[project.pk]))
        self.assertEqual(project.summary["rows"], 2496)
        self.assertEqual(project.summary["valid_sensor_count"], 3)
        self.assertEqual(project.summary["start"], "2026-11-17 17:00")
        self.assertEqual(project.summary["end"], "2026-11-20 14:15")
        self.assertFalse(project.summary["has_coordinates"])
        self.assertEqual(project.center_label, "센서2", "location text '온실 중앙' should only pre-select, not confirm")
        self.assertFalse(project.sensors_confirmed)
        name_page = self.client.get(response["Location"])
        self.assertContains(name_page, "GSO 온습도 5분 1주차 · 11/17~11/20")
        self.assertContains(name_page, "2496")

        self.client.post(reverse("studies:name", args=[project.pk]), {"name": "19번 단동온실 · 11월 1주차"})
        self.client.post(reverse("studies:greenhouse", args=[project.pk]), {"length_m": "30", "width_m": "8", "height_m": "4", "shape": "single"})
        # 가상 좌표(실측 아님): 1주차처럼 센서1·센서3이 대각선 양 끝, 센서2가 그 사이.
        response = self.client.post(reverse("studies:sensors", args=[project.pk]), {
            "center": "센서2", "center_decision": "accept", "recommended": "센서2", "confirm": "on",
            "include_0": "on", "include_1": "on", "include_2": "on",
            "x_0": "2", "y_0": "1", "z_0": "1.0", "x_1": "15", "y_1": "4", "z_1": "1.3", "x_2": "28", "y_2": "7", "z_2": "1.6",
        })
        self.assertRedirects(response, reverse("studies:analysis", args=[project.pk]))
        page = self.client.get(reverse("studies:analysis", args=[project.pk]))
        self.assertEqual(page.status_code, 200)
        result = page.context["result"]
        self.assertEqual(result["center"], "센서2")
        self.assertEqual(result["others"], ["센서1", "센서3"])
        project.refresh_from_db()
        self.assertEqual(project.center_source, "recommended")
        for index, variable in enumerate(("temperature", "humidity")):
            reference = self.reference_hourly(FIELD_FILE, "센서2", ["센서1", "센서3"], index)
            data = result["variables"][variable]
            for hour in range(24):
                rmse, mae, n = reference[hour]
                self.assertAlmostEqual(data["bins"][hour]["rmse"], rmse, places=4)
                self.assertAlmostEqual(data["bins"][hour]["mae"], mae, places=4)
                self.assertEqual(data["bins"][hour]["n"], n)
            self.assertAlmostEqual(data["overall"]["rmse"], reference["all"][0], places=4)
            self.assertLess(data["legacy_identity_max_error"], 1e-9)
            saved = WEEK1_OUTPUT / f"hourly_{variable}.csv"
            if saved.exists():
                unit = "°C" if variable == "temperature" else "%"  # 1단계 CLI 출력의 열 이름 단위
                with open(saved, encoding="utf-8-sig") as handle:
                    for row in csv.DictReader(handle):
                        item = data["overall"] if row["시간대"] == "전체" else data["bins"][int(row["시간대"])]
                        # 4.12 핵심 = 1단계 출력의 '중앙 vs 나머지 2점 평균', 4.11 참고값 = '중앙 vs 3점 평균'
                        self.assertAlmostEqual(item["rmse"], float(row[f"RMSE_중앙vs나머지2점평균({unit})"]), places=4)
                        self.assertAlmostEqual(item["rmse_legacy"], float(row[f"RMSE_중앙vs3점평균({unit})"]), places=4)
        # 15~16시는 11/18·11/19 이틀만 있다.
        self.assertEqual(result["variables"]["temperature"]["bins"][15]["days"], 2)
        self.assertContains(page, "Daily Plan")
        self.assertContains(page, "<strong>비교 센서 평균은 온실 전체의 참값이 아닙니다.</strong>", html=False)
        self.assertContains(page, "정수로 기록")

        # Raising the minimum valid days to 3 puts 15~16시 on hold; nothing else changes.
        self.client.post(reverse("studies:analysis", args=[project.pk]), {"min_valid_days": "3", "min_slots_per_day": "6", "temperature_tolerance": "0.5"})
        result = self.client.get(reverse("studies:analysis", args=[project.pk])).context["result"]
        holds = result["variables"]["temperature"]["hold_bins"]
        self.assertIn(15, holds)
        self.assertIn(16, holds)
        self.assertEqual(result["variables"]["temperature"]["bins"][0]["status"], "exceed")  # 0.850 > 0.5 (4.11 정의로는 0.567)
        self.assertEqual(result["variables"]["humidity"]["bins"][0]["status"], "unset")

        export = self.client.get(reverse("studies:export", args=[project.pk, "hourly"]))
        self.assertEqual(export.status_code, 200)
        table = list(csv.DictReader(io.StringIO(export.content.decode("utf-8-sig"))))
        self.assertEqual(len(table), 50)
        self.assertEqual(table[0]["변수"], "온도")


class UploadAndValidationTests(FlowMixin, TestCase):
    def test_korean_coordinate_csv_reads_coordinates_and_ids(self):
        Greenhouse.objects.create(pk=7, name="등록 온실", length_m=30, width_m=8, height_m=4)
        rows = synthetic_rows(days=1)
        for row in rows:
            row[1] = 7
        response = self.upload(korean_csv(rows))
        project = AnalysisProject.objects.get()
        self.assertTrue(project.summary["has_coordinates"])
        self.assertEqual(project.summary["greenhouse_ids"], ["7"])
        self.assertEqual({(s.label, s.x, s.y, s.z) for s in project.sensors.all()}, {("S1", 3, 4, 1.0), ("S2", 15, 4, 1.3), ("S3", 27, 4, 1.6)})
        self.client.post(reverse("studies:name", args=[project.pk]), {"name": "a"})
        page = self.client.get(reverse("studies:greenhouse", args=[project.pk]))
        self.assertContains(page, "이 치수 불러오기")
        self.assertIsNone(page.context["form"].initial.get("length_m"), "dimensions must not be inferred from CSV coordinates")
        self.assertEqual(response.status_code, 302)

    def test_english_columns_and_utc_offsets_are_localised(self):
        text = "timestamp,greenhouse_id,sensor_id,temperature,humidity,x,y,z\n"
        for sensor, temp in (("A", 10), ("B", 11), ("C", 12)):
            text += f"2026-11-17T00:00:00Z,,{sensor},{temp},50,1,1,1\n"
            text += f"2026-11-17T09:05:00+09:00,,{sensor},{temp},50,1,1,1\n"
        dataset = parse_text(text)
        self.assertEqual(sorted(dataset.frame["timestamp"].dt.strftime("%H:%M").unique()), ["09:00", "09:05"])

    def test_errors_are_explained_and_nothing_is_saved(self):
        cases = [
            ("bad.csv", "a,b,c\n1,2,3\n", "헤더"),
            ("two.csv", korean_csv([["2026-11-17 00:00", "", "S1", 10, 50, "", "", ""], ["2026-11-17 00:00", "", "S2", 10, 50, "", "", ""]]), "3개 이상"),
            ("data.xlsx", "x", "xlsx"),
        ]
        for name, text, expected in cases:
            response = self.upload(text, name=name)
            self.assertEqual(response.status_code, 400)
            self.assertContains(response, expected, status_code=400)
        self.assertContains(self.client.post(reverse("studies:upload"), {}), "CSV 파일을 선택", status_code=400)
        self.assertFalse(AnalysisProject.objects.exists())

    def test_missing_and_out_of_range_values_are_counted_not_filled(self):
        rows = synthetic_rows(days=1)
        rows[0][3] = ""        # blank temperature
        rows[3][3] = "error"   # non numeric (S1, next 5-min slot)
        rows[2][4] = 140       # impossible humidity
        self.upload(korean_csv(rows))
        warnings = " ".join(AnalysisProject.objects.get().summary["warnings"])
        self.assertIn("온도 빈 값 1개", warnings)
        self.assertIn("숫자가 아닌 값 1개", warnings)
        self.assertIn("허용 범위(0~100) 밖", warnings)
        dataset = parse_text(korean_csv(rows))
        self.assertEqual(int(dataset.frame["temperature"].isna().sum()), 2)
        result = run(dataset, dataset.periods[0], center="S2", others=["S1", "S3"], data_kind="measured", tolerances={})
        self.assertEqual(result["variables"]["temperature"]["excluded_slots"], 2)
        self.assertEqual(result["variables"]["humidity"]["excluded_slots"], 1)


class StepRulesTests(FlowMixin, TestCase):
    def test_steps_cannot_be_skipped(self):
        self.upload(korean_csv(synthetic_rows(days=1)))
        project = AnalysisProject.objects.get()
        self.assertRedirects(self.client.get(reverse("studies:analysis", args=[project.pk])), reverse("studies:name", args=[project.pk]))
        self.client.post(reverse("studies:name", args=[project.pk]), {"name": "a"})
        self.assertRedirects(self.client.get(reverse("studies:sensors", args=[project.pk])), reverse("studies:greenhouse", args=[project.pk]))

    def test_sensor_step_requires_confirmation_and_rejects_outside_coordinates(self):
        project, response = self.complete_project(korean_csv(synthetic_rows(days=1)), confirm=False)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(project.sensors_confirmed)
        project, response = self.complete_project(korean_csv(synthetic_rows(days=1)), dims=("20", "8", "4"))
        self.assertEqual(response.status_code, 400)
        self.assertIn("온실 밖 좌표", response.context["rows"][2]["error"])  # S3 x=27 > 20
        project, response = self.complete_project(korean_csv(synthetic_rows(days=1)), extra={"z_1": "3.9", "y_1": "0.2"})
        self.assertIn("아치", response.context["rows"][1]["error"])
        project, response = self.complete_project(korean_csv(synthetic_rows(days=1)), extra={"include_2": ""})
        self.assertContains(response, "비교 센서가 2개 이상", status_code=400)

    def test_shrinking_greenhouse_reopens_sensor_check_without_touching_registered_greenhouses(self):
        registered = Greenhouse.objects.create(name="기존", length_m=30, width_m=8, height_m=4)
        project, _ = self.complete_project(korean_csv(synthetic_rows(days=1)))
        self.assertTrue(project.sensors_confirmed)
        self.client.post(reverse("studies:greenhouse", args=[project.pk]), {"length_m": "20", "width_m": "8", "height_m": "4", "shape": "single"})
        project.refresh_from_db()
        self.assertFalse(project.sensors_confirmed)
        registered.refresh_from_db()
        self.assertEqual(float(registered.length_m), 30)
        self.assertFalse(Sensor.objects.exists())
        self.assertFalse(Measurement.objects.exists())


class AnalysisSemanticsTests(FlowMixin, TestCase):
    def test_known_deviation_hour_and_tolerance_states(self):
        project, _ = self.complete_project(korean_csv(synthetic_rows(days=3)))
        self.client.post(reverse("studies:analysis", args=[project.pk]), {"temperature_tolerance": "0.75", "humidity_tolerance": "", "min_valid_days": "2", "min_slots_per_day": "6"})
        result = self.client.get(reverse("studies:analysis", args=[project.pk])).context["result"]
        temperature = result["variables"]["temperature"]
        # 4.12: 평소 S2 = base+0.6, 나머지 평균 = base−0.15 -> 차이 0.75. 13시 S2 = base+2.1 -> 차이 2.25
        self.assertAlmostEqual(temperature["bins"][10]["rmse"], 0.75, places=6)
        self.assertAlmostEqual(temperature["bins"][13]["rmse"], 2.25, places=6)
        self.assertEqual(temperature["bins"][13]["status"], "exceed")
        self.assertEqual(temperature["bins"][10]["status"], "within")  # 0.75 <= 0.75
        self.assertEqual([a["index"] for a in temperature["attention"]], [13])
        self.assertEqual(result["variables"]["humidity"]["bins"][10]["status"], "unset")
        # 4.11 참고값(중앙 포함 3점 평균) = 2/3 × 0.75 = 0.5
        self.assertAlmostEqual(temperature["bins"][10]["rmse_legacy"], 0.5, places=6)
        self.assertAlmostEqual(temperature["bins"][10]["spread_mean"], 0.9, places=6)
        self.assertEqual(temperature["bins"][10]["n"], 36)
        self.assertEqual(temperature["bins"][10]["valid_days"], 3)

    def test_date_range_change_updates_results(self):
        project, _ = self.complete_project(korean_csv(synthetic_rows(days=3)))
        url = reverse("studies:analysis", args=[project.pk])
        self.assertEqual(self.client.get(url).context["result"]["expected_slots"], 3 * 288)
        self.client.post(url, {"start_date": "2026-11-18", "end_date": "2026-11-18", "min_valid_days": "1", "min_slots_per_day": "6"})
        result = self.client.get(url).context["result"]
        self.assertEqual(result["expected_slots"], 288)
        self.assertEqual(result["variables"]["temperature"]["bins"][5]["days"], 1)
        bad = self.client.post(url, {"start_date": "2026-11-25", "min_valid_days": "1", "min_slots_per_day": "6"})
        self.assertEqual(bad.status_code, 400)

    def test_projects_are_isolated(self):
        first, _ = self.complete_project(korean_csv(synthetic_rows(days=2, offsets=(0, 0.6, -0.3))), name="첫째")
        second, _ = self.complete_project(korean_csv(synthetic_rows(days=2, offsets=(0, 3.0, -0.3))), name="둘째")
        r1 = self.client.get(reverse("studies:analysis", args=[first.pk])).context["result"]
        r2 = self.client.get(reverse("studies:analysis", args=[second.pk])).context["result"]
        self.assertAlmostEqual(r1["variables"]["temperature"]["bins"][2]["rmse"], 0.75, places=6)
        self.assertAlmostEqual(r2["variables"]["temperature"]["bins"][2]["rmse"], 3.0 + 0.15, places=6)
        self.assertEqual(r1["expected_slots"], 2 * 288)
        self.assertEqual(ProjectSensor.objects.filter(project=first).count(), 3)

    def test_sensor_move_splits_periods_and_never_mixes_them(self):
        rows = synthetic_rows(days=2)
        for row in rows:
            if row[2] == "S3" and row[0] >= "2026-11-18":
                row[5] = 20  # S3 moved on day 2
        dataset = parse_text(korean_csv(rows))
        self.assertEqual(len(dataset.periods), 2)
        self.assertEqual(dataset.periods[1].start.strftime("%Y-%m-%d %H:%M"), "2026-11-18 00:00")
        self.assertEqual([len(dataset.segments[s]) for s in ("S1", "S2", "S3")], [1, 1, 2])
        project, _ = self.complete_project(korean_csv(rows))
        self.assertEqual(project.period_index, 0)
        result = self.client.get(reverse("studies:analysis", args=[project.pk])).context["result"]
        self.assertEqual(result["end"], "2026-11-17 23:55")
        page = self.client.get(reverse("studies:sensors", args=[project.pk]) + "?period=1")
        self.assertEqual(page.context["rows"][2]["x"], 20)
        self.assertContains(page, "위치 구간")

    def test_hour_without_enough_days_is_held_and_missing_hours_are_not_filled(self):
        # 03시는 11/17에만 관측, 11/18·11/19의 03시 기록은 아예 없다.
        rows = [row for row in synthetic_rows(days=3) if not (row[0][11:13] == "03" and row[0][:10] != "2026-11-17")]
        project, _ = self.complete_project(korean_csv(rows))
        result = self.client.get(reverse("studies:analysis", args=[project.pk])).context["result"]
        hour3 = result["variables"]["temperature"]["bins"][3]
        self.assertEqual(hour3["days"], 1)
        self.assertEqual(hour3["status"], "hold")
        self.assertEqual(hour3["n"], 12)
        self.assertEqual(hour3["expected"], 36)
        self.assertIsNone(result["timeseries"]["temperature"]["S2"][result["timeseries"]["stamps"].index("2026-11-18T03:00")])


class DemoAndPagesTests(FlowMixin, TestCase):
    def test_demo_project_is_labelled_and_analysed_separately(self):
        response = self.client.post(reverse("studies:demo"))
        project = AnalysisProject.objects.get()
        self.assertTrue(project.is_demo)
        self.assertTrue(project.has_dimensions)
        page = self.client.get(response["Location"])
        self.assertContains(page, "DEMO 예시 · 실측 아님")
        self.assertContains(page, "실측 결과가 아닙니다")
        self.client.post(reverse("studies:name", args=[project.pk]), {"name": "DEMO"})
        sensors = self.client.get(reverse("studies:sensors", args=[project.pk]))
        payload = {"center": "DEMO-B", "center_decision": "accept", "recommended": "DEMO-B", "confirm": "on"}
        for row in sensors.context["rows"]:
            payload.update({f"x_{row['index']}": row["x"], f"y_{row['index']}": row["y"], f"z_{row['index']}": row["z"], f"include_{row['index']}": "on"})
        self.client.post(reverse("studies:sensors", args=[project.pk]), payload)
        page = self.client.get(reverse("studies:analysis", args=[project.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertIsNotNone(page.context["result"])
        export = self.client.get(reverse("studies:export", args=[project.pk, "timeseries"]))
        self.assertIn("DEMO_", export["Content-Disposition"])

    def test_service_intro_is_home_and_flow_starts_from_it(self):
        home = self.client.get("/")
        self.assertEqual(home.resolver_match.url_name, "dashboard")
        self.assertContains(home, reverse("studies:home"))
        self.assertContains(home, "CSV로 분석 시작")
        self.assertContains(home, "도구")
        self.assertContains(self.client.get(reverse("studies:home")), "CSV 파일을 여기에 끌어다 놓으세요")
        for name in ("dashboard", "greenhouse-list", "analysis", "optimization", "simulator", "notifications", "report", "studies:list"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        self.assertEqual(reverse("dashboard"), "/")
        self.assertEqual(reverse("studies:home"), "/studies/new/")
