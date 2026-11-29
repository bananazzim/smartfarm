"""GSO 4.13 검증: 평균 상쇄·공간적 차이 분리, 측정 간격 범용화, 허용 오차 입력, 판정 자릿수, 구간 표기, 이전 배치 최적화 정리."""
import csv
import io
import math

import pandas as pd
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from .analysis import judge_text, resolve_valid_rule, run, time_bins
from .dataset import parse_text
from .forms import SettingsForm
from .intervals import detect_intervals, max_points_per_bin
from .models import AnalysisProject
from .test_gso412 import HEADER, build_rows, run_text
from .tests import FIELD_FILE, FlowMixin, korean_csv


def stamps(start="2026-11-17 00:00", periods=288, freq="5min"):
    return [f"{stamp:%Y-%m-%d %H:%M:%S}" for stamp in pd.date_range(start, periods=periods, freq=freq)]


def csv_for(values_by_sensor):
    """values_by_sensor: {sensor: [(stamp, t, h), ...]}"""
    rows = []
    for sensor, items in values_by_sensor.items():
        for stamp, t, h in items:
            rows.append([stamp, "Null", sensor, t, h, "", "", ""])
    rows.sort(key=lambda row: (row[0], row[2]))
    return korean_csv(rows, header=HEADER)


class CancellationTests(SimpleTestCase):
    """중앙 25, 비교 20·30 → 평균 25라 RMSE 0, 그러나 범위 10, 상쇄량 K = 5."""

    def setUp(self):
        rows = build_rows(["S1", "S2", "S3"], [s[:16] for s in stamps(periods=288 * 2)], lambda s, t, k: {"S1": (20, 60), "S2": (25, 60), "S3": (30, 60)}[s])
        self.text = korean_csv(rows, header=HEADER)

    def test_rmse_zero_but_spatial_difference_flagged(self):
        result = run_text(self.text, "S2", ["S1", "S3"], tolerances={"temperature": 0.5})
        temperature = result["variables"]["temperature"]
        overall = temperature["overall"]
        self.assertEqual(overall["rmse"], 0)
        self.assertEqual(overall["spread_mean"], 10)
        self.assertAlmostEqual(overall["indiv_mean"], 5)
        self.assertAlmostEqual(overall["cancel_mean"], 5)
        self.assertAlmostEqual(overall["cancel_share"], 1.0)
        self.assertEqual(overall["opposite_slots"], overall["n"])
        first = temperature["bins"][0]
        self.assertEqual(first["status"], "within")  # ① 일치도는 기준 이내
        self.assertEqual(first["range_status"], "unset")  # ② 범위 기준이 없으면 위험 판정을 하지 않는다
        self.assertTrue(first["cancel_dominant"])
        self.assertTrue(first["spatial_check"])
        self.assertTrue(any(reason.startswith("센서 간 상쇄 우세") for reason in first["spatial_reasons"]))
        self.assertEqual([flag["short"] for flag in first["spatial_flags"]], ["센서 간 상쇄"])  # 시간상쇄 → 동시상쇄 → 센서 간 상쇄
        self.assertEqual(first["cancel_tier"], "dominant")
        self.assertEqual(len(temperature["spatial"]), 24)

    def test_range_tolerance_is_judged_separately(self):
        result = run_text(self.text, "S2", ["S1", "S3"], tolerances={"temperature": 0.5}, range_tolerances={"temperature": 3.0})
        item = result["variables"]["temperature"]["bins"][5]
        self.assertEqual((item["status"], item["range_status"]), ("within", "exceed"))
        self.assertIn("센서 간 범위 기준 초과", item["spatial_reasons"])
        self.assertEqual([flag["short"] for flag in item["spatial_flags"]], ["범위초과", "센서 간 상쇄"])
        self.assertEqual(item["spread_over_ratio"], 1.0)
        loose = run_text(self.text, "S2", ["S1", "S3"], tolerances={"temperature": 0.5}, range_tolerances={"temperature": 12})["variables"]["temperature"]["bins"][5]
        self.assertEqual(loose["range_status"], "within")
        # 범위는 이내여도 상쇄 우세는 수학적 상태로 남는다(위험 판정과 별개).
        self.assertEqual([flag["key"] for flag in loose["spatial_flags"]], ["sync"])

    def test_same_side_deviation_has_no_cancellation(self):
        rows = build_rows(["S1", "S2", "S3"], [s[:16] for s in stamps(periods=288 * 2)], lambda s, t, k: {"S1": (20, 60), "S2": (25, 60), "S3": (22, 60)}[s])
        item = run_text(korean_csv(rows, header=HEADER), "S2", ["S1", "S3"])["variables"]["temperature"]["overall"]
        self.assertEqual(item["cancel_mean"], 0)
        self.assertEqual(item["opposite_slots"], 0)
        self.assertAlmostEqual(item["rmse"], 4)

    def test_cancellation_matches_formula_per_slot(self):
        """K(t) = mean|S_i − C| − |mean S_i − C| 를 순수 Python으로 다시 계산해 대조."""
        pattern = [(20, 25, 31), (24, 25, 25), (26, 25, 27), (23, 25, 28)]
        rows = []
        for k, stamp in enumerate(s[:16] for s in stamps(periods=288)):
            a, c, b = pattern[k % 4]
            rows += [[stamp, "Null", "S1", a, 60, "", "", ""], [stamp, "Null", "S2", c, 60, "", "", ""], [stamp, "Null", "S3", b, 60, "", "", ""]]
        result = run_text(korean_csv(rows, header=HEADER), "S2", ["S1", "S3"])
        expected = []
        for a, c, b in pattern:
            expected.append((abs(a - c) + abs(b - c)) / 2 - abs((a + b) / 2 - c))
        overall = result["variables"]["temperature"]["overall"]
        self.assertAlmostEqual(overall["cancel_mean"], sum(expected) / 4, places=6)
        series = result["timeseries"]["temperature"]["cancel"][:4]
        for got, want in zip(series, expected):
            self.assertAlmostEqual(got, want, places=4)

    def test_daily_bias_cancellation_is_distinguished(self):
        # 날짜마다 중앙이 +2, −2 → 구간 평균편차 0, RMSE 2. 같은 시각 센서 간 상쇄(K)는 없음.
        def value(sensor, stamp, k):
            sign = 1 if stamp.startswith("2026-11-17") else -1
            return {"S1": (20, 60), "S3": (20, 60), "S2": (20 + 2 * sign, 60)}[sensor]
        rows = build_rows(["S1", "S2", "S3"], [s[:16] for s in stamps(periods=288 * 2)], value)
        item = run_text(korean_csv(rows, header=HEADER), "S2", ["S1", "S3"])["variables"]["temperature"]["bins"][3]
        self.assertAlmostEqual(item["bias"], 0)
        self.assertAlmostEqual(item["rmse"], 2)
        self.assertTrue(item["daily_bias_cancel"])
        self.assertEqual(item["cancel_mean"], 0)
        # 날짜 간 상쇄와 센서 간 상쇄(K)는 따로 표시된다.
        self.assertAlmostEqual(item["date_cancel_share"], 1.0)
        self.assertTrue(item["date_cancel_dominant"])
        self.assertFalse(item["cancel_dominant"])
        self.assertEqual([flag["short"] for flag in item["spatial_flags"]], ["날짜 간 상쇄"])

    def test_small_daily_bias_flip_is_not_date_cancellation(self):
        # 하루 +2, 하루 −0.5 → 부호는 엇갈리지만 사라진 편차(0.5)가 남은 편차(0.75)보다 작아 날짜 간 상쇄 우세 아님.
        def value(sensor, stamp, k):
            delta = 2 if stamp.startswith("2026-11-17") else -0.5
            return {"S1": (20, 60), "S3": (20, 60), "S2": (20 + delta, 60)}[sensor]
        rows = build_rows(["S1", "S2", "S3"], [s[:16] for s in stamps(periods=288 * 2)], value)
        item = run_text(korean_csv(rows, header=HEADER), "S2", ["S1", "S3"])["variables"]["temperature"]["bins"][3]
        self.assertTrue(item["daily_bias_cancel"])
        self.assertAlmostEqual(item["date_cancel_share"], 0.4)
        self.assertFalse(item["date_cancel_dominant"])
        self.assertEqual(item["spatial_flags"], [])


class IntervalDetectionTests(SimpleTestCase):
    def frame_for(self, freq, periods, sensors=("S1", "S2", "S3"), jitter=None):
        rows = []
        for index, stamp in enumerate(pd.date_range("2026-11-17 00:00", periods=periods, freq=freq)):
            for sensor in sensors:
                shifted = stamp + pd.Timedelta(seconds=jitter(index, sensor)) if jitter else stamp
                rows.append({"timestamp": shifted, "sensor": sensor})
        return pd.DataFrame(rows)

    def test_common_intervals_are_recognised(self):
        for freq, minutes in (("1min", 1), ("5min", 5), ("10min", 10), ("15min", 15), ("30min", 30), ("1h", 60)):
            with self.subTest(freq=freq):
                report = detect_intervals(self.frame_for(freq, 100))
                self.assertEqual(report.minutes, minutes)
                self.assertFalse(report.irregular)
                self.assertAlmostEqual(report.tolerance_seconds, minutes * 60 * 0.2)

    def test_gaps_are_missing_not_irregular(self):
        frame = self.frame_for("10min", 200)
        frame = frame.loc[~frame["timestamp"].between("2026-11-17 05:00", "2026-11-17 09:00")]
        report = detect_intervals(frame)
        self.assertEqual(report.minutes, 10)
        self.assertFalse(report.irregular)

    def test_irregular_times_are_flagged(self):
        import random

        rng = random.Random(3)
        stamps_ = pd.Timestamp("2026-11-17") + pd.to_timedelta(sorted(rng.uniform(0, 86400 * 2) for _ in range(400)), unit="s")
        frame = pd.DataFrame([{"timestamp": stamp, "sensor": sensor} for stamp in stamps_ for sensor in ("S1", "S2", "S3")])
        self.assertTrue(detect_intervals(frame).irregular)

    def test_mixed_intervals_use_finest_grid(self):
        frame = pd.concat([self.frame_for("5min", 288, ("S1", "S2")), self.frame_for("15min", 96, ("S3",))])
        report = detect_intervals(frame)
        self.assertEqual(report.minutes, 5)
        self.assertTrue(report.mixed)
        self.assertEqual({item.sensor: item.minutes for item in report.sensors}, {"S1": 5, "S2": 5, "S3": 15})

    def test_points_per_bin(self):
        self.assertEqual(max_points_per_bin(5, 60), [12] * 24)
        self.assertEqual(max_points_per_bin(15, 30), [2] * 48)
        self.assertEqual(max_points_per_bin(60, 30)[:4], [1, 0, 1, 0])
        self.assertEqual(max_points_per_bin(1, 60)[0], 60)


class IntervalAnalysisTests(SimpleTestCase):
    def series_csv(self, freq, periods, value=lambda sensor, index: {"S1": 14, "S2": 15, "S3": 15}[sensor], start="2026-11-17 00:00"):
        data = {sensor: [(stamp, value(sensor, index), 60) for index, stamp in enumerate(stamps(start, periods, freq))] for sensor in ("S1", "S2", "S3")}
        return csv_for(data)

    def test_hourly_csv_is_not_expanded_to_five_minutes(self):
        text = self.series_csv("1h", 72)
        result = run_text(text, "S2", ["S1", "S3"], bin_minutes=60)
        self.assertEqual(result["interval_minutes"], 60)
        self.assertEqual(len(result["timeseries"]["stamps"]), 72)  # 관측 시각만큼, 복제 없음
        self.assertEqual(result["variables"]["temperature"]["overall"]["n"], 72)
        item = result["variables"]["temperature"]["bins"][3]
        self.assertEqual((item["n"], item["max_slots_per_day"], item["min_slots"], item["valid_days"]), (3, 1, 1, 3))
        self.assertEqual(item["status"], "unset")

    def test_hourly_csv_in_30_minute_mode_marks_empty_bins(self):
        result = run_text(self.series_csv("1h", 72), "S2", ["S1", "S3"], bin_minutes=30)
        bins = result["variables"]["temperature"]["bins"]
        self.assertEqual(bins[1]["status"], "nodata")
        self.assertEqual(bins[1]["n"], 0)
        self.assertEqual(bins[0]["n"], 3)
        self.assertEqual(len(result["empty_bins"]), 24)
        self.assertTrue(any("1시간 단위로 보기를 권합니다" in w for w in result["warnings"]))
        # 전체 값은 분석 단위와 무관
        hourly = run_text(self.series_csv("1h", 72), "S2", ["S1", "S3"], bin_minutes=60)
        self.assertEqual(result["variables"]["temperature"]["overall"]["rmse"], hourly["variables"]["temperature"]["overall"]["rmse"])

    def test_valid_day_rule_scales_with_interval(self):
        for freq, minutes, bin_minutes, top, need in (("1min", 1, 60, 60, 30), ("10min", 10, 60, 6, 3), ("15min", 15, 60, 4, 2), ("15min", 15, 30, 2, 1), ("30min", 30, 30, 1, 1)):
            with self.subTest(freq=freq, bin=bin_minutes):
                periods = 3 * 24 * 60 // minutes
                result = run_text(self.series_csv(freq, periods), "S2", ["S1", "S3"], bin_minutes=bin_minutes)
                item = result["variables"]["temperature"]["bins"][2]
                self.assertEqual((item["max_slots_per_day"], item["min_slots"]), (top, need))
                self.assertEqual(item["valid_days"], 3)
                self.assertEqual(item["n"], 3 * top)

    def test_user_valid_ratio(self):
        rule = resolve_valid_rule(60, 10, valid_ratio=0.8)
        self.assertEqual(rule["min_by_bin"][0], 5)  # ceil(6 × 0.8)
        legacy = resolve_valid_rule(60, 5, hourly=8)
        self.assertEqual((legacy["min_by_bin"][0], legacy["source"]), (8, "user"))  # 4.12 관측 수 기준 유지
        ratio_on_five = resolve_valid_rule(30, 5, valid_ratio=0.5)
        self.assertEqual(ratio_on_five["min_by_bin"][0], 3)

    def test_mixed_interval_sensor_is_compared_only_at_its_own_times(self):
        data = {
            "S1": [(stamp, 14, 60) for stamp in stamps(periods=288 * 2, freq="5min")],
            "S2": [(stamp, 15, 60) for stamp in stamps(periods=288 * 2, freq="5min")],
            "S3": [(stamp, 16, 60) for stamp in stamps(periods=96 * 2, freq="15min")],
        }
        result = run_text(csv_for(data), "S2", ["S1", "S3"])
        temperature = result["variables"]["temperature"]
        self.assertEqual(result["interval_minutes"], 5)
        self.assertEqual(temperature["overall"]["n"], 96 * 2)
        self.assertTrue(any("측정 간격이 다릅니다" in note for note in result["notes"]))
        self.assertTrue(any(item["reason"].startswith("일부 센서만") for item in temperature["exclusions"]))

    def test_small_clock_offsets_are_aligned_once(self):
        def jittered(sensor_offset):
            return [(f"{stamp + pd.Timedelta(seconds=sensor_offset):%Y-%m-%d %H:%M:%S}", 15, 60) for stamp in pd.date_range("2026-11-17", periods=288 * 2, freq="5min")]
        data = {"S1": jittered(0), "S2": jittered(20), "S3": jittered(-40)}
        result = run_text(csv_for(data), "S2", ["S1", "S3"])
        self.assertEqual(result["variables"]["temperature"]["overall"]["n"], 576)
        self.assertTrue(any("가장 가까운 격자 시각 하나에 배정" in note for note in result["notes"]))

    def test_offsets_beyond_tolerance_are_excluded_with_reason(self):
        data = {
            "S1": [(stamp, 15, 60) for stamp in stamps(periods=288 * 2)],
            "S2": [(stamp, 15, 60) for stamp in stamps(periods=288 * 2)],
            "S3": [(f"{pd.Timestamp(stamp) + pd.Timedelta(minutes=2):%Y-%m-%d %H:%M:%S}", 15, 60) for stamp in stamps(periods=288 * 2)],
        }
        text = csv_for(data)
        strict = run_text(text, "S2", ["S1", "S3"])
        self.assertEqual(strict["variables"]["temperature"]["overall"]["n"], 0)
        self.assertEqual(strict["variables"]["temperature"]["exclusions"][0]["count"], 576)
        loose = run_text(text, "S2", ["S1", "S3"], align_tolerance_minutes=2.5)
        self.assertEqual(loose["variables"]["temperature"]["overall"]["n"], 576)

    def test_irregular_data_holds_all_judgements(self):
        import random

        rng = random.Random(11)
        base = pd.Timestamp("2026-11-17")
        offsets = sorted(rng.uniform(0, 86400 * 3) for _ in range(500))
        data = {sensor: [(f"{base + pd.Timedelta(seconds=o):%Y-%m-%d %H:%M:%S}", 15, 60) for o in offsets] for sensor in ("S1", "S2", "S3")}
        result = run_text(csv_for(data), "S2", ["S1", "S3"], tolerances={"temperature": 0.5})
        self.assertTrue(result["irregular"])
        self.assertTrue(all(item["status"] in {"hold", "nodata"} for item in result["variables"]["temperature"]["bins"]))


class PrecisionTests(SimpleTestCase):
    def test_judge_text_expands_digits_near_threshold(self):
        self.assertEqual(judge_text(0.6038, 0.6), "0.604")
        self.assertEqual(judge_text(0.60004, 0.6), "0.60004")  # 0.6000으로 보이면 '초과'와 모순
        self.assertEqual(judge_text(0.5996, 0.6), "0.5996")
        self.assertEqual(judge_text(0.4, 0.6), "0.40")
        self.assertEqual(judge_text(0.6, 0.6), "0.60")
        self.assertEqual(judge_text(1.2345, None), "1.23")

    def test_week1_15h_is_exceed_and_shown_with_enough_digits(self):
        text = FIELD_FILE.read_text(encoding="utf-8-sig")
        result = run_text(text, "센서2", ["센서1", "센서3"], tolerances={"temperature": 0.6})
        item = result["variables"]["temperature"]["bins"][15]
        self.assertGreater(item["rmse"], 0.6)
        self.assertEqual(item["status"], "exceed")
        self.assertEqual(item["rmse_text"], "0.604")

    def test_judgement_uses_unrounded_value(self):
        # 차이 0.60004가 계속되면 RMSE 0.60004 > 0.6 → 초과(4.12는 소수 4자리 0.6000으로 반올림해 이내로 판정했음)
        rows = build_rows(["S1", "S2", "S3"], [s[:16] for s in stamps(periods=288 * 2)], lambda s, t, k: {"S1": (10, 60), "S3": (10, 60), "S2": (10.60004, 60)}[s])
        item = run_text(korean_csv(rows, header=HEADER), "S2", ["S1", "S3"], tolerances={"temperature": 0.6})["variables"]["temperature"]["bins"][0]
        self.assertEqual(item["status"], "exceed")
        self.assertEqual(item["rmse_text"], "0.60004")


class WeekOneRegressionTests(SimpleTestCase):
    def test_overall_values_are_unchanged_from_4_12(self):
        text = FIELD_FILE.read_text(encoding="utf-8-sig")
        for bin_minutes in (30, 60):
            result = run_text(text, "센서2", ["센서1", "센서3"], bin_minutes=bin_minutes)
            self.assertEqual(result["interval_minutes"], 5)
            self.assertEqual((result["min_slots"], result["slots_per_bin"]), (6, 12) if bin_minutes == 60 else (3, 6))
            temperature, humidity = result["variables"]["temperature"]["overall"], result["variables"]["humidity"]["overall"]
            self.assertAlmostEqual(temperature["rmse"], 0.5754, places=4)
            self.assertAlmostEqual(humidity["rmse"], 1.8044, places=4)
            self.assertEqual(temperature["n"], 832)
            self.assertEqual(result["variables"]["temperature"]["exclusions"], [])


class SettingsInputTests(TestCase, FlowMixin):
    VALUES = ("0.1", "0.5", "1.0", "1.5", "2.0", "2.5", "3.0", "3.01")
    FIELDS = ("temperature_tolerance", "humidity_tolerance", "temperature_range_tolerance", "humidity_range_tolerance")

    def test_tolerance_values_are_accepted_by_server_and_html_step(self):
        form = SettingsForm()
        for name in self.FIELDS:
            attrs = form.fields[name].widget.attrs
            step, low = float(attrs["step"]), float(attrs["min"])
            for raw in self.VALUES:
                with self.subTest(field=name, value=raw):
                    value = float(raw)
                    steps = (value - low) / step
                    self.assertAlmostEqual(steps, round(steps), places=6, msg="브라우저 step 검사를 통과해야 함")
                    bound = SettingsForm({name: raw, "min_valid_days": "2"})
                    self.assertTrue(bound.is_valid(), bound.errors)
                    self.assertAlmostEqual(bound.cleaned_data[name], value)

    def test_invalid_tolerances_are_rejected(self):
        for name in self.FIELDS:
            for raw in ("-1", "0", "nan", "inf", "abc", "1e9"):
                with self.subTest(field=name, value=raw):
                    self.assertFalse(SettingsForm({name: raw, "min_valid_days": "2"}).is_valid())

    def test_saving_settings_persists_new_fields(self):
        project, _ = self.complete_project(FIELD_FILE.read_text(encoding="utf-8-sig"), center="센서2")
        url = reverse("studies:analysis", args=[project.pk])
        response = self.client.post(url, {"bin": "60", "temperature_tolerance": "2.0", "humidity_tolerance": "2.5", "humidity_range_tolerance": "3.01", "min_valid_days": "2", "valid_ratio_percent": "50", "align_tolerance_minutes": "1"})
        self.assertEqual(response.status_code, 302)
        project.refresh_from_db()
        self.assertEqual((project.temperature_tolerance, project.humidity_tolerance, project.humidity_range_tolerance), (2.0, 2.5, 3.01))
        self.assertEqual((project.valid_ratio_percent, project.align_tolerance_minutes, project.settings_version), (50, 1.0, "4.13"))
        page = self.client.get(url)
        self.assertContains(page, "판정 요약")
        self.assertContains(page, "② 공간적 차이")
        self.assertContains(page, "고급 설정")
        self.assertContains(page, "14~15시")

    def test_export_has_new_labels_and_columns(self):
        project, _ = self.complete_project(FIELD_FILE.read_text(encoding="utf-8-sig"), center="센서2")
        export = self.client.get(reverse("studies:export", args=[project.pk, "hourly"]) + "?bin=60")
        rows = list(csv.DictReader(io.StringIO(export.content.decode("utf-8-sig"))))
        self.assertEqual(rows[1]["구간"], "1~2시")
        self.assertEqual((rows[1]["구간시작(포함)"], rows[1]["구간끝(미포함)"]), ("01:00", "02:00"))
        self.assertEqual(rows[0]["측정간격"], "5분")
        self.assertIn("평균_상쇄량K(°C)", rows[0])
        self.assertIn("판정_공간적차이", rows[0])


class LegacyOptimizationRetiredTests(TestCase):
    def test_retired_pages_and_menu(self):
        from greenhouses.models import Greenhouse

        Greenhouse.objects.create(name="정리 확인 온실", length_m=8, width_m=4, height_m=3.5)
        for name in ("optimization", "report"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "정리된 기능")
        home = self.client.get(reverse("dashboard"))
        self.assertNotContains(home, 'href="/optimization/')
        self.assertNotContains(home, "센서 배치 (이전 버전)")
        self.assertEqual(self.client.get(reverse("simulator")).status_code, 200)

    @override_settings(GSO_LEGACY_OPTIMIZATION=True)
    def test_flag_restores_legacy_pages(self):
        from greenhouses.models import Greenhouse

        Greenhouse.objects.create(name="복원 확인 온실", length_m=8, width_m=4, height_m=3.5)
        self.assertNotContains(self.client.get(reverse("optimization")), "정리된 기능")


class ProjectDataPreservationTests(TestCase, FlowMixin):
    def test_existing_412_project_keeps_values(self):
        project, _ = self.complete_project(FIELD_FILE.read_text(encoding="utf-8-sig"), center="센서2")
        AnalysisProject.objects.filter(pk=project.pk).update(settings_version="4.12", temperature_tolerance=0.6, min_slots_per_day=8)
        project.refresh_from_db()
        page = self.client.get(reverse("studies:analysis", args=[project.pk]))
        self.assertNotContains(page, "허용 오차를 다시 검토해 주세요")
        self.assertEqual(page.context["result"]["min_slots"], 8)  # 4.12 관측 수 기준을 그대로 유지
        project.refresh_from_db()
        self.assertEqual((project.settings_version, project.temperature_tolerance, project.min_slots_per_day), ("4.12", 0.6, 8))


class DateCancellationRawValueTests(SimpleTestCase):
    def test_exact_half_is_judged_on_unrounded_daily_bias(self):
        # 날짜별 평균편차 −1/6, 0, +1/2 → 비율 정확히 50%. 4자리 반올림값(−0.1667)으로 계산하면 50.01%가 되어 잘못 표시된다.
        from .analysis import _date_cancellation
        valid = [{"bias": -0.1667, "bias_raw": -1 / 6}, {"bias": 0.0, "bias_raw": 0.0}, {"bias": 0.5, "bias_raw": 0.5}]
        result = _date_cancellation(valid)
        self.assertTrue(result["daily_bias_cancel"])
        self.assertAlmostEqual(result["date_cancel_share"], 0.5)
        self.assertFalse(result["date_cancel_dominant"])

class ChartPayloadTests(SimpleTestCase):
    def test_every_bin_field_read_by_results_js_is_sent(self):
        """상세 패널이 읽는 item.* 필드가 화면 데이터(CHART_BIN_KEYS)에 모두 있어야 한다(없으면 패널이 깨짐)."""
        import re
        from pathlib import Path

        from .views import CHART_BIN_KEYS

        js = (Path(__file__).resolve().parent.parent / "static" / "js" / "study-results.js").read_text(encoding="utf-8")
        used = set(re.findall(r"\bitem\.([a-z_]+)", js))
        self.assertIn("spatial_flags", used)
        self.assertEqual(sorted(used - set(CHART_BIN_KEYS)), [])
