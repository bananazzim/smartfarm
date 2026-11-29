"""GSO 4.12 검증: 중앙 vs 나머지 N−1개 평균, 30분/1시간 구간, 유효일, 중앙 센서 추천, 결측·예외, 1주차 회귀.

계산 검증은 프로젝트 코드와 별개인 순수 Python(math, csv) 재계산과 대조한다.
"""
import csv
import io
import math
import random
from collections import defaultdict
from pathlib import Path

import pandas as pd
from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .analysis import bin_index, bin_table, resolve_min_slots, run, time_bins
from .center import recommend_center
from .dataset import parse_text
from .models import AnalysisProject
from .tests import FIELD_FILE, FlowMixin, IndependentReferenceMixin, korean_csv

ROUND = 5.01e-5  # 엔진은 표시값을 소수 4자리로 반올림한다(반 단위 + 부동소수 여유).
HEADER = "측정일시,온실ID,센서ID,온도(°C),습도(%),X좌표(m),Y좌표(m),Z좌표(m)"


def build_rows(sensors, stamps, value, positions=None):
    """value(sensor, stamp, k) -> (temperature, humidity); None은 빈 값, "skip"은 행 자체를 뺀다."""
    rows = []
    for k, stamp in enumerate(stamps):
        for sensor in sensors:
            item = value(sensor, stamp, k)
            if item == "skip":
                continue
            t, h = item
            x, y, z = (positions or {}).get(sensor, ("", "", ""))
            rows.append([stamp, "Null", sensor, "" if t is None else t, "" if h is None else h, x, y, z])
    return rows


def stamps_for(days=2, start="2026-11-17 00:00", freq="5min"):
    return [f"{stamp:%Y-%m-%d %H:%M}" for stamp in pd.date_range(start, periods=days * 288, freq=freq)]


def reference(rows, center, others, variable_index, bin_minutes):
    """순수 Python: 5분 칸별 값 → 중앙 − 나머지 평균 → 구간별 RMSE·MAE·BIAS·n과 센서 간 범위."""
    slots = defaultdict(dict)
    for row in rows:
        value = row[3 + variable_index]
        if value != "":
            slots[row[0]][row[2]] = float(value)
    group = [center, *others]
    diffs, spreads = defaultdict(list), defaultdict(list)
    for stamp, values in slots.items():
        if not all(sensor in values for sensor in group):
            continue
        mean = sum(values[s] for s in others) / len(others)
        key = (int(stamp[11:13]) * 60 + int(stamp[14:16])) // bin_minutes
        spread = max(values[s] for s in group) - min(values[s] for s in group)
        for target in (key, "all"):
            diffs[target].append(values[center] - mean)
            spreads[target].append(spread)
    out = {}
    for key, d in diffs.items():
        out[key] = {
            "rmse": math.sqrt(sum(x * x for x in d) / len(d)),
            "mae": sum(abs(x) for x in d) / len(d),
            "bias": sum(d) / len(d),
            "n": len(d),
            "spread_mean": sum(spreads[key]) / len(spreads[key]),
            "spread_max": max(spreads[key]),
        }
    return out


def run_text(text, center, others, **kwargs):
    dataset = parse_text(text)
    return run(dataset, dataset.periods[0], center=center, others=others, data_kind="measured", tolerances=kwargs.pop("tolerances", {}), **kwargs)


class CoreComparisonTests(SimpleTestCase):
    """10.1 기본 계산: 센서 N개, 중앙이 어느 ID여도 중앙 vs 나머지 N−1개 평균."""

    def check(self, sensors, center):
        rng = random.Random(len(sensors) * 101 + sensors.index(center))
        rows = build_rows(sensors, stamps_for(days=2), lambda s, t, k: (round(15 + rng.uniform(-2, 2), 2), round(70 + rng.uniform(-6, 6), 2)))
        others = [s for s in sensors if s != center]
        for bin_minutes in (30, 60):
            result = run_text(korean_csv(rows, header=HEADER), center, others, bin_minutes=bin_minutes)
            self.assertEqual(result["center"], center)
            self.assertNotIn(center, result["others"])
            self.assertEqual(result["others_count"], len(sensors) - 1)
            for index, variable in enumerate(("temperature", "humidity")):
                ref = reference(rows, center, others, index, bin_minutes)
                data = result["variables"][variable]
                self.assertEqual(len(data["bins"]), 24 * 60 // bin_minutes)
                for item in data["bins"]:
                    expected = ref[item["index"]]
                    self.assertAlmostEqual(item["rmse"], expected["rmse"], delta=ROUND)
                    self.assertAlmostEqual(item["mae"], expected["mae"], delta=ROUND)
                    self.assertAlmostEqual(item["bias"], expected["bias"], delta=ROUND)
                    self.assertEqual(item["n"], expected["n"])
                    self.assertAlmostEqual(item["spread_mean"], expected["spread_mean"], delta=ROUND)
                    self.assertAlmostEqual(item["spread_max"], expected["spread_max"], delta=ROUND)
                self.assertAlmostEqual(data["overall"]["rmse"], ref["all"]["rmse"], delta=ROUND)
                # 4.11 참고값 = (N−1)/N × 핵심 편차
                self.assertAlmostEqual(data["overall"]["rmse_legacy"], ref["all"]["rmse"] * (len(sensors) - 1) / len(sensors), delta=ROUND)

    def test_three_sensors_centre_vs_two(self):
        for center in ("S1", "S2", "S3"):
            self.check(["S1", "S2", "S3"], center)

    def test_four_sensors_centre_vs_three(self):
        for center in ("S1", "S4"):
            self.check(["S1", "S2", "S3", "S4"], center)

    def test_six_sensors_centre_vs_five(self):
        for center in ("S2", "S6"):
            self.check(["S1", "S2", "S3", "S4", "S5", "S6"], center)

    def test_sensor_id_sort_order_does_not_change_centre(self):
        # 자연 정렬(S2 < S10)과 중앙 지정은 무관해야 한다.
        self.check(["S10", "S2", "S9"], "S10")

    def test_low_rmse_can_hide_large_spread(self):
        # 중앙 25, 비교 20·30 → 비교 평균 25, RMSE 0, 센서 간 범위 10
        rows = build_rows(["C", "A", "B"], stamps_for(days=1), lambda s, t, k: ({"C": 25, "A": 20, "B": 30}[s], 60))
        result = run_text(korean_csv(rows, header=HEADER), "C", ["A", "B"])
        temperature = result["variables"]["temperature"]
        self.assertEqual(temperature["overall"]["rmse"], 0.0)
        self.assertEqual(temperature["overall"]["spread_max"], 10.0)
        item = temperature["bins"][14]
        self.assertEqual(item["spread_high"], "B")
        self.assertEqual(item["spread_low"], "A")
        self.assertEqual(item["spread_max_at"], "2026-11-17 14:00")
        self.assertEqual(item["spread_max_count"], 12)
        self.assertEqual({p["sensor"]: p["bias"] for p in item["pairs"]}, {"A": 5.0, "B": -5.0})

    def test_fewer_than_three_sensors_is_rejected(self):
        rows = build_rows(["S1", "S2", "S3"], stamps_for(days=1), lambda s, t, k: (15, 60))
        dataset = parse_text(korean_csv(rows, header=HEADER))
        with self.assertRaisesMessage(ValueError, "2개 이상"):
            run(dataset, dataset.periods[0], center="S1", others=["S2"], data_kind="measured", tolerances={})
        with self.assertRaises(ValueError):
            run(dataset, dataset.periods[0], center="S1", others=["S1", "S2"], data_kind="measured", tolerances={})


class TimeBinTests(SimpleTestCase):
    """10.2 시간 구간."""

    def test_bin_boundaries(self):
        stamps = pd.DatetimeIndex(["2026-11-17 14:00", "2026-11-17 14:25", "2026-11-17 14:30", "2026-11-17 14:55", "2026-11-17 23:55", "2026-11-18 00:00"])
        self.assertEqual(list(bin_index(stamps, 30)), [28, 28, 29, 29, 47, 0])
        self.assertEqual(list(bin_index(stamps, 60)), [14, 14, 14, 14, 23, 0])
        half = time_bins(30)
        self.assertEqual(len(half), 48)
        self.assertEqual(len(time_bins(60)), 24)
        # GSO 4.13: 끝 시각은 포함하지 않는 표기(14:00 이상 14:30 미만). 1시간은 '14~15시'.
        self.assertEqual(half[28]["label"], "14:00~14:30")
        self.assertEqual(half[29]["label"], "14:30~15:00")
        self.assertEqual(half[47]["label"], "23:30~24:00")
        self.assertEqual((half[47]["start"], half[47]["end"]), ("23:30", "24:00"))
        self.assertEqual(time_bins(60)[14]["label"], "14~15시")
        self.assertEqual(time_bins(60)[0]["label"], "0~1시")
        self.assertEqual(time_bins(60)[23]["label"], "23~24시")

    def test_midnight_goes_to_next_day_first_bin(self):
        stamps = stamps_for(days=2)
        rows = build_rows(["S1", "S2", "S3"], stamps, lambda s, t, k: (15 + (1 if s == "S2" else 0), 60))
        result = run_text(korean_csv(rows, header=HEADER), "S2", ["S1", "S3"], bin_minutes=30)
        first = result["variables"]["temperature"]["bins"][0]
        self.assertEqual([day["date"] for day in first["daily"]], ["2026-11-17", "2026-11-18"])
        last = result["variables"]["temperature"]["bins"][47]
        self.assertEqual([day["n"] for day in last["daily"]], [6, 6])

    def test_each_bin_is_recomputed_from_raw_differences(self):
        # 14:00~14:29 차이 1, 14:30~14:59 차이 3 → 1시간 RMSE = √((6·1²+6·3²)/12) = √5 (두 30분 RMSE의 평균 2가 아님)
        def value(sensor, stamp, k):
            minute = int(stamp[14:16])
            bump = (1 if minute < 30 else 3) if stamp[11:13] == "14" and sensor == "S2" else 0
            return (15 + bump, 60)
        rows = build_rows(["S1", "S2", "S3"], stamps_for(days=2), value)
        text = korean_csv(rows, header=HEADER)
        half = run_text(text, "S2", ["S1", "S3"], bin_minutes=30)["variables"]["temperature"]
        hour = run_text(text, "S2", ["S1", "S3"], bin_minutes=60)["variables"]["temperature"]
        self.assertAlmostEqual(half["bins"][28]["rmse"], 1.0)
        self.assertAlmostEqual(half["bins"][29]["rmse"], 3.0)
        self.assertAlmostEqual(hour["bins"][14]["rmse"], math.sqrt(5), delta=ROUND)
        self.assertNotAlmostEqual(hour["bins"][14]["rmse"], (1 + 3) / 2, places=2)
        self.assertEqual(half["overall"]["rmse"], hour["overall"]["rmse"])
        self.assertEqual(half["overall"]["n"], hour["overall"]["n"])


class ValidDayTests(SimpleTestCase):
    """10.3 유효일."""

    def rows(self):
        # 14:00~14:29: 11/17 3개, 11/18 2개, 11/19 3개 / 14:30~14:59: 11/17 3개, 11/19 2개
        keep = {
            "2026-11-17": {"14:00", "14:05", "14:10", "14:30", "14:35", "14:40"},
            "2026-11-18": {"14:00", "14:05"},
            "2026-11-19": {"14:00", "14:05", "14:10", "14:30", "14:35"},
        }
        stamps = [stamp for stamp in stamps_for(days=3) if stamp[11:16] in keep[stamp[:10]] or stamp[11:13] != "14"]
        return korean_csv(build_rows(["S1", "S2", "S3"], stamps, lambda s, t, k: (15 + (0.5 if s == "S2" else 0), 60)), header=HEADER)

    def test_default_thresholds(self):
        text = self.rows()
        half = run_text(text, "S2", ["S1", "S3"], bin_minutes=30, tolerances={"temperature": 1.0})
        self.assertEqual(half["min_slots"], 3)
        bin28 = half["variables"]["temperature"]["bins"][28]
        self.assertEqual([(d["n"], d["valid"]) for d in bin28["daily"]], [(3, True), (2, False), (3, True)])
        self.assertEqual(bin28["valid_days"], 2)
        self.assertEqual(bin28["status"], "within")  # 유효일 2일 → 판정 진행
        bin29 = half["variables"]["temperature"]["bins"][29]
        self.assertEqual(bin29["valid_days"], 1)
        self.assertEqual(bin29["status"], "hold")  # 유효일 1일 → 보류
        self.assertTrue(bin29["computable"])
        self.assertFalse(bin29["judgeable"])
        self.assertAlmostEqual(bin29["rmse"], 0.5)  # 보류여도 RMSE는 참고값으로 계산
        hour = run_text(text, "S2", ["S1", "S3"], bin_minutes=60, tolerances={"temperature": 1.0})
        self.assertEqual(hour["min_slots"], 6)
        bin14 = hour["variables"]["temperature"]["bins"][14]
        self.assertEqual([(d["n"], d["valid"]) for d in bin14["daily"]], [(6, True), (2, False), (5, False)])
        self.assertEqual(bin14["status"], "hold")

    def test_user_thresholds_are_respected(self):
        text = self.rows()
        half = run_text(text, "S2", ["S1", "S3"], bin_minutes=30, min_slots_half_hour=2)
        self.assertEqual(half["min_slots_source"], "user")
        self.assertEqual(half["variables"]["temperature"]["bins"][28]["valid_days"], 3)
        hour = run_text(text, "S2", ["S1", "S3"], bin_minutes=60, min_slots_per_day=5)
        self.assertEqual(hour["variables"]["temperature"]["bins"][14]["valid_days"], 2)
        self.assertEqual(hour["variables"]["temperature"]["bins"][14]["status"], "unset")
        strict = run_text(text, "S2", ["S1", "S3"], bin_minutes=30, min_valid_days=3)
        self.assertEqual(strict["variables"]["temperature"]["bins"][28]["status"], "hold")

    def test_resolve_min_slots(self):
        self.assertEqual(resolve_min_slots(60, hourly=6), (6, "default"))
        self.assertEqual(resolve_min_slots(30, hourly=6), (3, "default"))
        self.assertEqual(resolve_min_slots(60, hourly=8), (8, "user"))
        self.assertEqual(resolve_min_slots(30, hourly=8), (4, "derived"))
        self.assertEqual(resolve_min_slots(30, hourly=7), (4, "derived"))
        self.assertEqual(resolve_min_slots(30, hourly=6, half_hourly=2), (2, "user"))
        self.assertEqual(resolve_min_slots(30, hourly=None), (3, "default"))


class CenterRecommendationUnitTests(SimpleTestCase):
    """10.4 중앙 센서 자동 추천(순수 함수)."""

    @staticmethod
    def rows(points, locations=None, included=None):
        return [{"label": label, "x": x, "y": y, "included": (included or {}).get(label, True), "rows": 10, "location": (locations or {}).get(label, "")} for label, (x, y) in points.items()]

    def test_exact_and_nearest(self):
        exact = recommend_center(self.rows({"S1": (3, 1), "S2": (15, 4), "S3": (27, 7)}), 30, 8)
        self.assertEqual((exact["status"], exact["sensor"], exact["distance"]), ("ok", "S2", 0.0))
        near = recommend_center(self.rows({"S1": (3, 1), "S2": (13, 5), "S3": (27, 7)}), 30, 8)
        self.assertEqual((near["status"], near["sensor"]), ("ok", "S2"))
        self.assertEqual([item["label"] for item in near["distances"]], ["S2", "S1", "S3"])

    def test_tie_is_not_decided(self):
        tie = recommend_center(self.rows({"S1": (13, 4), "S2": (15, 0), "S3": (17, 4)}), 30, 8)
        self.assertEqual(tie["status"], "tie")
        self.assertIsNone(tie["sensor"])
        self.assertEqual(tie["tied"], ["S1", "S3"])

    def test_missing_coordinates_fall_back_to_manual(self):
        result = recommend_center(self.rows({"S1": (3, 1), "S2": (None, None), "S3": (27, 7)}), 30, 8)
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("S2", result["reason"])
        # 분석 제외 센서의 좌표는 필요 없다.
        result = recommend_center(self.rows({"S1": (3, 1), "S2": (15, 4), "S3": (27, 7), "S4": (None, None)}, included={"S4": False}), 30, 8)
        self.assertEqual(result["sensor"], "S2")
        self.assertEqual(recommend_center(self.rows({"S1": (1, 1)}), None, 8)["status"], "unavailable")

    def test_location_text_conflict(self):
        result = recommend_center(self.rows({"S1": (3, 1), "S2": (15, 4), "S3": (27, 7)}, locations={"S1": "온실 중앙"}), 30, 8)
        self.assertEqual(result["sensor"], "S2")
        self.assertEqual(result["location_center"], "S1")
        self.assertTrue(result["conflict"])


class CenterConfirmationFlowTests(FlowMixin, TestCase):
    """10.4 화면 흐름: 추천 확인·거부·수동 선택·기존 지정 보존."""

    def setUp(self):
        positions = {"S1": (2, 1, 1.0), "S2": (15, 4, 1.3), "S3": (28, 7, 1.6)}  # 가상 대각선 배치(실측 아님)
        self.text = korean_csv(build_rows(["S1", "S2", "S3"], stamps_for(days=2), lambda s, t, k: ({"S1": 15, "S2": 16, "S3": 14}[s], 60), positions=positions), header=HEADER)

    def test_decision_is_required_when_a_recommendation_exists(self):
        project, response = self.complete_project(self.text, decision="")
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "실제 중앙 센서가 맞는지", status_code=400)
        self.assertFalse(project.sensors_confirmed)
        self.assertEqual(response.context["recommendation"]["sensor"], "S2")

    def test_accepting_uses_the_recommended_sensor(self):
        project, response = self.complete_project(self.text, center="S1", decision="accept", extra={"recommended": "S2"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual((project.center_label, project.center_source), ("S2", "recommended"))
        result = self.client.get(reverse("studies:analysis", args=[project.pk])).context["result"]
        self.assertEqual((result["center"], result["others"]), ("S2", ["S1", "S3"]))
        self.assertAlmostEqual(result["variables"]["temperature"]["overall"]["rmse"], 1.5)

    def test_rejecting_allows_another_id(self):
        project, response = self.complete_project(self.text, center="S3", decision="manual")
        self.assertEqual(response.status_code, 302)
        self.assertEqual((project.center_label, project.center_source), ("S3", "manual"))
        result = self.client.get(reverse("studies:analysis", args=[project.pk])).context["result"]
        self.assertEqual(result["others"], ["S1", "S2"])
        self.assertAlmostEqual(result["variables"]["temperature"]["overall"]["bias"], 14 - 15.5)

    def test_stale_recommendation_is_rejected(self):
        project, response = self.complete_project(self.text, decision="accept", extra={"recommended": "S1"})
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "추천 센서가 S2(으)로 바뀌었습니다", status_code=400)

    def test_csv_without_coordinates_uses_manual_selection(self):
        text = korean_csv(build_rows(["S1", "S2", "S3"], stamps_for(days=1), lambda s, t, k: (15, 60)), header=HEADER)
        project, response = self.complete_project(text, center="S1", decision="")
        self.assertEqual(response.status_code, 302)
        self.assertEqual((project.center_label, project.center_source), ("S1", "manual"))
        page = self.client.get(reverse("studies:sensors", args=[project.pk]))
        self.assertEqual(page.context["recommendation"]["status"], "unavailable")

    def test_tie_requires_manual_choice(self):
        positions = {"S1": (13, 4, 1.0), "S2": (15, 0.5, 1.0), "S3": (17, 4, 1.0)}
        text = korean_csv(build_rows(["S1", "S2", "S3"], stamps_for(days=1), lambda s, t, k: (15, 60), positions=positions), header=HEADER)
        project, response = self.complete_project(text, center="S3", decision="accept")
        self.assertEqual(response.status_code, 302)
        self.assertEqual((project.center_label, project.center_source), ("S3", "manual"))

    def test_existing_explicit_centre_is_not_overwritten(self):
        project, _ = self.complete_project(self.text, center="S3", decision="manual")
        AnalysisProject.objects.filter(pk=project.pk).update(center_source="")  # 4.11에서 지정한 프로젝트처럼
        page = self.client.get(reverse("studies:sensors", args=[project.pk]))
        self.assertEqual(page.context["center"], "S3")
        self.assertEqual(page.context["decision"], "")
        self.assertContains(page, "자동 추천으로 덮어쓰지 않습니다")
        project.refresh_from_db()
        self.assertEqual(project.center_label, "S3")
        self.assertEqual(self.client.get(reverse("studies:analysis", args=[project.pk])).context["result"]["center"], "S3")


class MissingAndEdgeCaseTests(SimpleTestCase):
    """10.5 결측값과 예외."""

    sensors = ["S1", "S2", "S3"]

    def test_temperature_and_humidity_missing_are_judged_separately(self):
        def value(sensor, stamp, k):
            t, h = 15 + (1 if sensor == "S2" else 0), 60
            if sensor == "S1" and k == 3:
                t = None  # 비교 센서 온도만 결측
            if sensor == "S3" and k in (5, 6):
                h = None  # 비교 센서 습도만 결측
            if sensor == "S2" and k == 9:
                t = None  # 중앙 센서 결측
            return (t, h)
        rows = build_rows(self.sensors, stamps_for(days=1), value)
        result = run_text(korean_csv(rows, header=HEADER), "S2", ["S1", "S3"])
        self.assertEqual(result["variables"]["temperature"]["excluded_slots"], 2)
        self.assertEqual(result["variables"]["humidity"]["excluded_slots"], 2)
        self.assertEqual(result["variables"]["temperature"]["overall"]["n"], 286)
        self.assertEqual(result["variables"]["temperature"]["coverage"]["partial"], 2)
        ts = result["timeseries"]["temperature"]
        self.assertIsNone(ts["diff"][3])
        self.assertIsNone(ts["mean_others"][3], "no partial mean when a comparison sensor is missing")

    def test_different_intervals_are_not_interpolated_and_warn(self):
        def value(sensor, stamp, k):
            if sensor == "S3" and int(stamp[14:16]) % 15:
                return "skip"  # S3는 15분 간격
            return (15, 60)
        rows = build_rows(self.sensors, stamps_for(days=1), value)
        result = run_text(korean_csv(rows, header=HEADER), "S2", ["S1", "S3"])
        temperature = result["variables"]["temperature"]
        self.assertEqual(temperature["overall"]["n"], 96)
        self.assertEqual(temperature["bins"][10]["n"], 4)
        self.assertTrue(any("33%" in w for w in result["warnings"]))

    def test_duplicate_timestamps_are_averaged_and_reported(self):
        rows = build_rows(self.sensors, stamps_for(days=1), lambda s, t, k: (15, 60))
        rows.append(["2026-11-17 00:00", "Null", "S1", 17, 60, "", "", ""])
        result = run_text(korean_csv(rows, header=HEADER), "S2", ["S1", "S3"])
        self.assertTrue(any("중복" in note for note in result["notes"]))
        self.assertEqual(result["timeseries"]["temperature"]["S1"][0], 16.0)

    def test_more_sensors_fewer_complete_slots(self):
        sensors = [f"S{i}" for i in range(1, 7)]
        rng = random.Random(7)
        missing = {(s, k) for s in sensors for k in range(288) if rng.random() < 0.13}
        rows = build_rows(sensors, stamps_for(days=1), lambda s, t, k: (None, 60) if (s, k) in missing else (15, 60))
        text = korean_csv(rows, header=HEADER)
        three = run_text(text, "S1", ["S2", "S3"])["variables"]["temperature"]["overall"]["n"]
        six = run_text(text, "S1", sensors[1:])
        self.assertLess(six["variables"]["temperature"]["overall"]["n"], three)
        self.assertTrue(any("센서가 많거나" in w for w in six["warnings"]))

    def test_position_change_keeps_periods_separate_in_30_minute_mode(self):
        positions = {"S1": (2, 1, 1), "S2": (15, 4, 1), "S3": (28, 7, 1)}
        rows = build_rows(self.sensors, stamps_for(days=2), lambda s, t, k: (15, 60), positions=positions)
        for row in rows:
            if row[2] == "S3" and row[0] >= "2026-11-18":
                row[6] = 4  # S3 이동(일렬 재배치 같은 경우)
        dataset = parse_text(korean_csv(rows, header=HEADER))
        self.assertEqual(len(dataset.periods), 2)
        for period in dataset.periods:
            result = run(dataset, period, center="S2", others=["S1", "S3"], data_kind="measured", tolerances={}, bin_minutes=30)
            self.assertEqual(result["expected_slots"], 288)


class Week1RegressionTests(IndependentReferenceMixin, SimpleTestCase):
    """10.6 1주차 실측 CSV 회귀."""

    def setUp(self):
        if not FIELD_FILE.exists():
            self.skipTest("week-1 field CSV is not available")
        self.dataset = parse_text(FIELD_FILE.read_text(encoding="utf-8-sig"))

    def result(self, bin_minutes):
        return run(self.dataset, self.dataset.periods[0], center="센서2", others=["센서1", "센서3"], data_kind="measured", tolerances={}, bin_minutes=bin_minutes)

    def test_overall_values_and_both_modes(self):
        results = {b: self.result(b) for b in (30, 60)}
        for b, result in results.items():
            temperature, humidity = result["variables"]["temperature"], result["variables"]["humidity"]
            self.assertEqual(round(temperature["overall"]["rmse"], 3), 0.575)
            self.assertEqual(round(humidity["overall"]["rmse"], 3), 1.804)
            self.assertEqual(round(temperature["overall"]["rmse_legacy"], 3), 0.384)  # 4.11 값은 참고로만
            self.assertEqual(round(humidity["overall"]["rmse_legacy"], 3), 1.203)
            self.assertNotEqual(temperature["overall"]["rmse"], temperature["overall"]["rmse_legacy"])
            self.assertEqual(temperature["overall"]["n"], 832)
            self.assertEqual(len(temperature["bins"]), 24 * 60 // b)
            for index, variable in enumerate(("temperature", "humidity")):
                ref = self.reference_hourly(FIELD_FILE, "센서2", ["센서1", "센서3"], index, bin_minutes=b)
                for item in result["variables"][variable]["bins"]:
                    if item["index"] in ref:
                        rmse, mae, n = ref[item["index"]]
                        self.assertAlmostEqual(item["rmse"], rmse, delta=ROUND)
                        self.assertAlmostEqual(item["mae"], mae, delta=ROUND)
                        self.assertEqual(item["n"], n)
                    else:
                        self.assertEqual(item["n"], 0)
                        self.assertEqual(item["status"], "hold")
        for variable in ("temperature", "humidity"):
            a, b = results[30]["variables"][variable]["overall"], results[60]["variables"][variable]["overall"]
            for key in ("rmse", "mae", "bias", "n", "max_abs", "spread_mean", "spread_max", "rmse_legacy"):
                self.assertEqual(a[key], b[key], f"{variable} {key} must not depend on the bin size")
        # 1시간 RMSE는 두 30분 구간의 원시 편차를 합쳐 다시 계산한 값(n 가중 제곱평균)이다.
        half, hour = results[30]["variables"]["temperature"]["bins"], results[60]["variables"]["temperature"]["bins"]
        for h in range(24):
            a, b = half[2 * h], half[2 * h + 1]
            if a["n"] and b["n"]:
                pooled = math.sqrt((a["n"] * a["rmse"] ** 2 + b["n"] * b["rmse"] ** 2) / (a["n"] + b["n"]))
                self.assertAlmostEqual(hour[h]["rmse"], pooled, places=3)

    def test_bin_table_records_mode_and_comparison(self):
        table = bin_table(self.result(30))
        self.assertEqual(len(table), 2 * 49)
        self.assertEqual(set(table["분석단위"]), {"30분"})
        self.assertTrue(all("중앙 제외" in value for value in table["비교기준"]))
        core = sorted(c for c in table.columns if c.startswith("일치도RMSE"))
        self.assertEqual(core, ["일치도RMSE_중앙vs나머지2개평균(%p)", "일치도RMSE_중앙vs나머지2개평균(°C)"])
        overall = table.loc[(table["변수"] == "온도") & (table["구간"] == "전체")].iloc[0]
        self.assertAlmostEqual(overall["일치도RMSE_중앙vs나머지2개평균(°C)"], 0.5754, delta=ROUND)
        self.assertAlmostEqual(overall["참고_4.11방식RMSE_중앙vs중앙포함3개평균(°C)"], 0.3836, delta=ROUND)
        self.assertTrue(any(c.startswith("참고_4.11방식") for c in table.columns))


class AnalysisPageModeTests(FlowMixin, TestCase):
    """10.7 일부(서버 렌더링): 30분/1시간 전환, CSV 내보내기, 기존 프로젝트 안내."""

    def setUp(self):
        self.text = korean_csv(build_rows(["S1", "S2", "S3"], stamps_for(days=2), lambda s, t, k: ({"S1": 15, "S2": 16, "S3": 14}[s], 60)), header=HEADER)

    def test_toggle_and_export(self):
        project, _ = self.complete_project(self.text)
        url = reverse("studies:analysis", args=[project.pk])
        default = self.client.get(url)
        self.assertEqual(default.context["bin_minutes"], 60)
        self.assertEqual(len(default.context["timetable"]), 24)
        half = self.client.get(url + "?bin=30")
        self.assertEqual(len(half.context["timetable"]), 48)
        self.assertContains(half, 'class="segmented-option is-active" href="?bin=30#timetable"')
        self.assertEqual(self.client.get(url + "?bin=15").context["bin_minutes"], 60)
        self.assertEqual(half.context["result"]["variables"]["temperature"]["overall"]["rmse"], default.context["result"]["variables"]["temperature"]["overall"]["rmse"])
        export = self.client.get(reverse("studies:export", args=[project.pk, "hourly"]) + "?bin=30")
        rows = list(csv.DictReader(io.StringIO(export.content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 98)
        self.assertEqual(rows[0]["분석단위"], "30분")
        self.assertEqual(rows[0]["구간"], "00:00~00:30")
        self.assertEqual(rows[0]["구간끝(미포함)"], "00:30")
        self.assertIn("30min", export["Content-Disposition"])
        series = self.client.get(reverse("studies:export", args=[project.pk, "timeseries"]) + "?bin=30")
        header = series.content.decode("utf-8-sig").splitlines()[0]
        self.assertIn("구간(30분)", header)
        self.assertIn("온도_S2[중앙](°C)", header)
        # 설정 저장 후 선택한 분석 단위를 유지한다.
        response = self.client.post(url, {"bin": "30", "min_valid_days": "2", "min_slots_per_day": "6"})
        self.assertEqual(response["Location"], url + "?bin=30#timetable")

    def test_legacy_tolerance_warning(self):
        project, _ = self.complete_project(self.text)
        AnalysisProject.objects.filter(pk=project.pk).update(settings_version="4.11", temperature_tolerance=0.5)
        url = reverse("studies:analysis", args=[project.pk])
        self.assertContains(self.client.get(url), "허용 오차를 다시 검토해 주세요")
        self.client.post(url, {"temperature_tolerance": "0.5", "min_valid_days": "2", "min_slots_per_day": "6"})
        project.refresh_from_db()
        self.assertEqual(project.settings_version, "4.13")
        self.assertNotContains(self.client.get(url), "허용 오차를 다시 검토해 주세요")
        self.assertIsNone(project.min_slots_per_half_hour, "30분 기준은 사용자가 정하지 않으면 비워 둔다(자동)")
