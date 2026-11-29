"""GSO 4.13.1 검증: 판정 기준 권장 기본값, 상쇄 단계(우세·참고)와 분해능 주의, 명칭 통일, 근접 배치(기기 편차) 분석.

실측 회귀 기대값은 1주차 CSV에서 독립 계산(docs/gso_4_13_report/addendum_2026-11-23/followup/study.py)과 대조한 값이다.
"""
import csv
import io

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from . import analysis as engine
from .analysis import _date_cancellation, cancel_tier, recommended_criteria, run
from .dataset import parse_text
from .models import AnalysisProject
from .test_gso412 import HEADER, build_rows, run_text
from .test_gso413 import stamps
from .tests import FIELD_FILE, FlowMixin, korean_csv

WEEK1 = FIELD_FILE.read_text(encoding="utf-8-sig") if FIELD_FILE.exists() else None


def week1(**kwargs):
    dataset = parse_text(WEEK1)
    return run(dataset, dataset.periods[0], center="센서2", others=["센서1", "센서3"], data_kind="measured", **kwargs)


class RecommendedCriteriaTests(SimpleTestCase):
    def test_integer_records_use_integer_table(self):
        values = recommended_criteria({"temperature": 1.0, "humidity": 1.0})["values"]
        self.assertEqual(values, {"temperature_tolerance": 0.7, "humidity_tolerance": 3.0, "temperature_range_tolerance": 1.5, "humidity_range_tolerance": 5.0})

    def test_fine_records_use_fine_table(self):
        values = recommended_criteria({"temperature": 0.1, "humidity": 0.1})["values"]
        self.assertEqual((values["temperature_tolerance"], values["temperature_range_tolerance"]), (0.5, 1.0))
        self.assertEqual((values["humidity_tolerance"], values["humidity_range_tolerance"]), (3.0, 5.0))

    def test_unknown_resolution_falls_back_to_conservative_table(self):
        values = recommended_criteria({"temperature": None, "humidity": None})["values"]
        self.assertEqual(values["temperature_tolerance"], 0.7)

    def test_tolerance_below_rounding_floor_warns_but_runs(self):
        notes = engine.resolution_warnings({"temperature": 0.3, "humidity": 3.0}, {"temperature": 1.0, "humidity": 1.0})
        self.assertEqual(len(notes), 1)
        self.assertIn("반올림", notes[0])
        self.assertEqual(engine.resolution_warnings({"temperature": 0.36}, {"temperature": 1.0}), [])


class CancelTierTests(SimpleTestCase):
    def test_boundaries_are_exclusive(self):
        self.assertEqual(cancel_tier(0.5), "note")  # 정확히 50%는 우세가 아니다
        self.assertEqual(cancel_tier(0.5000001), "dominant")
        self.assertEqual(cancel_tier(0.3), "none")  # 정확히 30%는 참고가 아니다
        self.assertEqual(cancel_tier(0.31), "note")
        self.assertEqual(cancel_tier(0.0), "none")
        self.assertEqual(cancel_tier(None), "na")  # 분모 0

    def test_user_threshold_and_note_tier(self):
        self.assertEqual(cancel_tier(0.45, threshold=0.4), "dominant")
        self.assertEqual(cancel_tier(0.35, threshold=0.4), "note")
        self.assertEqual(cancel_tier(0.29, threshold=0.25), "dominant")
        self.assertEqual(cancel_tier(0.25, threshold=0.25), "none")  # 기준이 30% 이하면 참고 단계 없음


class DateCancellationResolutionTests(SimpleTestCase):
    def days(self, *biases):
        return [{"bias_raw": value} for value in biases]

    def test_small_flip_under_integer_records_is_resolution_caution(self):
        # 1주차 온도 10~11시와 같은 모양: +0.25, −0.29, 0.00 → 비율 92%이지만 일별 편차 크기 평균 0.18 < 0.5
        result = _date_cancellation(self.days(0.25, -0.2917, 0.0), resolution=1.0)
        self.assertTrue(result["date_cancel_dominant"])
        self.assertTrue(result["date_cancel_resolution_caution"])
        self.assertAlmostEqual(result["date_cancel_size"], 0.1806, places=4)

    def test_same_flip_with_fine_records_is_not_resolution_caution(self):
        result = _date_cancellation(self.days(0.25, -0.2917, 0.0), resolution=0.1)
        self.assertTrue(result["date_cancel_dominant"])
        self.assertFalse(result["date_cancel_resolution_caution"])

    def test_averages_of_integer_records_are_not_invalidated(self):
        # 정수 기록이어도 일별 평균편차 크기가 0.5 이상이면 그대로 우세(무조건 무효 처리하지 않음)
        result = _date_cancellation(self.days(0.75, -0.5), resolution=1.0)
        self.assertTrue(result["date_cancel_dominant"])
        self.assertFalse(result["date_cancel_resolution_caution"])
        self.assertAlmostEqual(result["date_cancel_size"], 0.625)
        self.assertAlmostEqual(result["date_cancel_net"], 0.125)

    def test_zero_and_missing(self):
        zeros = _date_cancellation(self.days(0.0, 0.0), resolution=1.0)
        self.assertIsNone(zeros["date_cancel_share"])  # 분모 0
        self.assertEqual(zeros["date_cancel_tier"], "none")
        self.assertFalse(zeros["date_cancel_dominant"])
        empty = _date_cancellation([], resolution=1.0)
        self.assertEqual((empty["date_cancel_tier"], empty["date_cancel_days"]), ("na", 0))
        one = _date_cancellation(self.days(1.0), resolution=1.0)
        self.assertFalse(one["daily_bias_cancel"])


class FlagLevelTests(SimpleTestCase):
    def flip_rows(self, delta):
        def value(sensor, stamp, k):
            sign = 1 if stamp.startswith("2026-11-17") else -1
            return {"S1": (20, 60), "S3": (20, 60), "S2": (20 + sign * delta, 60)}[sensor]
        return korean_csv(build_rows(["S1", "S2", "S3"], [s[:16] for s in stamps(periods=288 * 2)], value), header=HEADER)

    def test_resolution_flag_is_counted_separately(self):
        # 소수 기록(0.1 단위)이라 분해능은 0.1 → 크기 0.3은 분해능 주의 아님
        item = run_text(self.flip_rows(0.3), "S2", ["S1", "S3"], tolerances={"temperature": 1.0})["variables"]["temperature"]
        self.assertEqual(item["bins"][3]["spatial_flags"][0]["level"], "primary")
        self.assertEqual(len(item["spatial"]), 24)
        self.assertEqual(item["resolution_watch"], [])

    def test_exceed_hides_badge_but_keeps_values(self):
        item = run_text(self.flip_rows(2), "S2", ["S1", "S3"], tolerances={"temperature": 1.0})["variables"]["temperature"]["bins"][3]
        self.assertEqual(item["status"], "exceed")
        self.assertEqual(item["spatial_flags"], [])
        self.assertTrue(item["cancel_hidden_by_exceed"])
        self.assertAlmostEqual(item["date_cancel_share"], 1.0)

    def test_all_equal_sensors_have_no_cancellation_and_no_crash(self):
        text = korean_csv(build_rows(["S1", "S2", "S3"], [s[:16] for s in stamps(periods=288 * 2)], lambda s, t, k: (20, 60)), header=HEADER)
        item = run_text(text, "S2", ["S1", "S3"], tolerances={"temperature": 0.5})["variables"]["temperature"]["bins"][0]
        self.assertIsNone(item["cancel_share"])  # 개별 차이 합 0 → 분모 0
        self.assertEqual(item["cancel_tier"], "na")
        self.assertEqual(item["spatial_flags"], [])

    def test_missing_sensor_values_are_excluded_not_filled(self):
        def value(sensor, stamp, k):
            if sensor == "S3" and k % 3 == 0:
                return (None, None)
            return {"S1": (19, 60), "S2": (20, 60), "S3": (21, 60)}[sensor]
        text = korean_csv(build_rows(["S1", "S2", "S3"], [s[:16] for s in stamps(periods=288 * 2)], value), header=HEADER)
        overall = run_text(text, "S2", ["S1", "S3"])["variables"]["temperature"]["overall"]
        self.assertEqual(overall["n"], 288 * 2 - 192)
        self.assertAlmostEqual(overall["cancel_share"], 1.0)


class Week1RegressionTests(SimpleTestCase):
    """1주차 실측 회귀값(1시간 · 독립 계산과 일치)."""

    def setUp(self):
        if WEEK1 is None:
            self.skipTest("1주차 CSV 없음")

    def labels(self, items, level=None):
        return [item["label"] for item in items]

    def test_new_defaults(self):
        result = week1(tolerances={"temperature": 0.7, "humidity": 3.0}, range_tolerances={"temperature": 1.5, "humidity": 5.0})
        t, h = result["variables"]["temperature"], result["variables"]["humidity"]
        self.assertEqual({k: t["status_counts"][k] for k in ("within", "caution", "exceed")}, {"within": 10, "caution": 11, "exceed": 3})
        self.assertEqual({k: h["status_counts"][k] for k in ("within", "caution", "exceed")}, {"within": 15, "caution": 5, "exceed": 4})
        self.assertEqual(t["range_counts"]["within"], 24)
        self.assertEqual({k: h["range_counts"][k] for k in ("within", "caution", "exceed")}, {"within": 21, "caution": 1, "exceed": 2})
        self.assertEqual(self.labels(h["spatial"]), ["2~3시", "3~4시", "6~7시", "9~10시", "10~11시", "11~12시", "21~22시", "22~23시"])
        self.assertEqual(t["spatial"], [])  # 온도 날짜 간 상쇄는 모두 분해능 주의로 내려감
        self.assertEqual(self.labels(t["resolution_watch"]), ["10~11시", "11~12시", "13~14시"])
        self.assertEqual(result["recommended"]["values"]["temperature_tolerance"], 0.7)

    def test_old_example_criteria_before_after(self):
        result = week1(tolerances={"temperature": 0.6, "humidity": 2.5}, range_tolerances={"humidity": 5.0})
        t, h = result["variables"]["temperature"], result["variables"]["humidity"]
        self.assertEqual({k: t["status_counts"][k] for k in ("within", "caution", "exceed")}, {"within": 6, "caution": 8, "exceed": 10})
        # 4.13 추가변경: 온도 날짜 간 상쇄 2구간 → 4.13.1: 별도 확인 0 + 분해능 주의 2
        self.assertEqual(t["spatial"], [])
        self.assertEqual(self.labels(t["resolution_watch"]), ["10~11시", "11~12시"])
        self.assertEqual(len(h["spatial"]), 8)  # 습도는 그대로 8구간

    def test_lower_thresholds_flag_most_hours(self):
        h40 = week1(tolerances={"humidity": 3.0}, cancel_threshold=0.4)["variables"]["humidity"]
        h30 = week1(tolerances={"humidity": 3.0}, cancel_threshold=0.3)["variables"]["humidity"]
        self.assertEqual((len(h40["spatial"]), len(h30["spatial"])), (14, 16))

    def test_time_cancel_values_visible_without_badge(self):
        h = week1(tolerances={"humidity": 3.0})["variables"]["humidity"]
        zero = h["bins"][0]  # 0~1시 습도: 정확히 50% → 우세 아님, 참고
        self.assertEqual((zero["cancel_share"], zero["cancel_tier"]), (0.5, "note"))
        self.assertFalse(any(flag["key"] == "sync" for flag in zero["spatial_flags"]))
        famous = h["bins"][14]  # 14~15시: ① 초과라 배지 없음, 값은 남음
        self.assertTrue(famous["cancel_hidden_by_exceed"])
        self.assertAlmostEqual(famous["date_cancel_share"], 0.9333, places=4)


class CsvTermsTests(SimpleTestCase):
    def test_columns_use_unified_terms(self):
        if WEEK1 is None:
            self.skipTest("1주차 CSV 없음")
        table = engine.bin_table(week1(tolerances={"temperature": 0.7, "humidity": 3.0}))
        columns = list(table.columns)
        for name in ("센서 간 상쇄_비율(K합/개별차이합)", "센서 간 상쇄_단계(같은 시각)", "센서 간 상쇄_분해능주의", "날짜 간 상쇄_단계(같은 시간대)", "날짜 간 상쇄_분해능주의",
                     "날짜 간 상쇄_일별편차크기평균(°C)", "상쇄_우세기준(%)", "공간적차이_분해능주의", "상쇄_배지생략(①초과)"):
            self.assertIn(name, columns)
        self.assertFalse(any(old in name for name in columns for old in ("시간상쇄", "동시상쇄", "날짜상쇄")))
        row = table[(table["변수"] == "온도") & (table["구간"] == "10~11시")].iloc[0]
        self.assertEqual(row["날짜 간 상쇄_단계(같은 시간대)"], "우세")
        self.assertEqual(row["날짜 간 상쇄_분해능주의"], "예")
        self.assertEqual(row["공간적차이_별도확인"], "")
        self.assertTrue(row["공간적차이_분해능주의"].startswith("날짜 간 상쇄 우세("))


class CriteriaFlowTests(TestCase, FlowMixin):
    def setUp(self):
        if WEEK1 is None:
            self.skipTest("1주차 CSV 없음")
        self.project, _ = self.complete_project(WEEK1, center="센서2")
        self.url = reverse("studies:analysis", args=[self.project.pk])

    def post(self, **values):
        payload = {"bin": "60", "action": "save", "min_valid_days": "2"}
        payload.update({key: "" if value is None else str(value) for key, value in values.items()})
        return self.client.post(self.url, payload)

    def test_new_project_gets_defaults_once(self):
        page = self.client.get(self.url)
        self.project.refresh_from_db()
        self.assertEqual(self.project.criteria_state, "default")
        self.assertEqual(self.project.criteria_values, {"temperature_tolerance": 0.7, "humidity_tolerance": 3.0, "temperature_range_tolerance": 1.5, "humidity_range_tolerance": 5.0})
        self.assertContains(page, "예시 운영 기준")
        self.assertContains(page, "권장 기본값 사용 중")

    def test_user_values_are_not_overwritten_and_restore_works(self):
        self.client.get(self.url)
        response = self.post(temperature_tolerance=0.9, humidity_tolerance=3.0, temperature_range_tolerance=1.5, humidity_range_tolerance=5.0, cancel_threshold_percent=40)
        self.assertEqual(response.status_code, 302)
        self.project.refresh_from_db()
        self.assertEqual((self.project.criteria_state, self.project.temperature_tolerance), ("custom", 0.9))
        page = self.client.get(self.url)
        self.project.refresh_from_db()
        self.assertEqual(self.project.temperature_tolerance, 0.9)  # 다시 열어도 덮어쓰지 않음
        self.assertContains(page, 'data-testid="origin-temperature_tolerance">사용자 수정')
        self.assertEqual(page.context["result"]["cancel_threshold"], 0.4)
        self.client.post(self.url, {"bin": "60", "action": "restore_defaults"})
        self.project.refresh_from_db()
        self.assertEqual((self.project.criteria_state, self.project.temperature_tolerance), ("default", 0.7))
        self.assertEqual(self.project.cancel_threshold_percent, 40)  # 고급 설정은 그대로

    def test_clearing_all_keeps_unset_state(self):
        self.client.get(self.url)
        self.post()
        self.project.refresh_from_db()
        self.assertTrue(self.project.criteria_unset)
        page = self.client.get(self.url)
        self.project.refresh_from_db()
        self.assertTrue(self.project.criteria_unset)  # 미설정 상태를 존중(자동으로 다시 채우지 않음)
        self.assertContains(page, "권장 기본값 적용")

    def test_typing_exact_defaults_counts_as_default(self):
        self.client.get(self.url)
        self.post(temperature_tolerance=0.7, humidity_tolerance=3.0, temperature_range_tolerance=1.5, humidity_range_tolerance=5.0)
        self.project.refresh_from_db()
        self.assertEqual(self.project.criteria_state, "default")

    def test_invalid_inputs_are_rejected(self):
        self.client.get(self.url)
        for field, value in (("temperature_tolerance", "-1"), ("humidity_tolerance", "0"), ("temperature_range_tolerance", "nan"), ("cancel_threshold_percent", "10"), ("cancel_threshold_percent", "95"), ("humidity_range_tolerance", "abc")):
            response = self.post(**{field: value})
            self.assertEqual(response.status_code, 400, (field, value))
        self.project.refresh_from_db()
        self.assertEqual(self.project.temperature_tolerance, 0.7)

    def test_existing_custom_project_with_no_criteria_is_left_alone(self):
        AnalysisProject.objects.filter(pk=self.project.pk).update(criteria_state="custom")
        self.client.get(self.url)
        self.project.refresh_from_db()
        self.assertTrue(self.project.criteria_unset)

    def test_csv_export_reflects_threshold(self):
        self.client.get(self.url)
        self.post(temperature_tolerance=0.7, humidity_tolerance=3.0, temperature_range_tolerance=1.5, humidity_range_tolerance=5.0, cancel_threshold_percent=40)
        response = self.client.get(reverse("studies:export", args=[self.project.pk, "hourly"]) + "?bin=60")
        rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
        self.assertEqual({row["상쇄_우세기준(%)"] for row in rows}, {"40.0"})


class ColocatedTests(TestCase, FlowMixin):
    def text(self):
        def value(sensor, stamp, k):
            base = 15 + (k % 12) * 0.1
            return {"S1": (base, 60), "S2": (base + 1, 62), "S3": (base, 59)}[sensor]
        return korean_csv(build_rows(["S1", "S2", "S3"], [s[:16] for s in stamps(periods=288)], value), header=HEADER)

    def test_pairwise_offsets(self):
        dataset = parse_text(self.text())
        out = engine.pairwise_offsets(dataset, dataset.periods[0], ["S1", "S2", "S3"], data_kind="measured")
        pairs = {(p["a"], p["b"]): p for p in out["variables"]["temperature"]["pairs"]}
        self.assertAlmostEqual(pairs[("S1", "S2")]["bias"], -1)
        self.assertAlmostEqual(pairs[("S1", "S2")]["sd"], 0)
        self.assertAlmostEqual(pairs[("S1", "S2")]["rmse"], 1)
        self.assertEqual(pairs[("S1", "S3")]["same_share"], 1.0)
        humidity = {(p["a"], p["b"]): p for p in out["variables"]["humidity"]["pairs"]}
        self.assertAlmostEqual(humidity[("S2", "S3")]["bias"], 3)
        skipped = engine.pairwise_offsets(dataset, dataset.periods[0], ["S1", "S2", "S3"], data_kind="measured", skip_minutes=60)
        self.assertEqual(skipped["variables"]["temperature"]["pairs"][0]["n"], 288 - 12)

    def test_colocated_project_shows_pairs_not_spatial_judgement(self):
        project, _ = self.complete_project(self.text(), center="S2")
        AnalysisProject.objects.filter(pk=project.pk).update(experiment_design="colocated", stabilization_minutes=30)
        page = self.client.get(reverse("studies:analysis", args=[project.pk]))
        self.assertContains(page, 'data-testid="pairwise-card"')
        self.assertNotContains(page, 'class="plan-row"')
        self.assertNotContains(page, 'id="analysis-data"')
        response = self.client.get(reverse("studies:export", args=[project.pk, "pairs"]))
        rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 6)  # 온도·습도 × 3쌍
        self.assertEqual(rows[0]["안정화제외(분)"], "30")

    def test_design_is_saved_from_name_step(self):
        response = self.upload(self.text())
        project = AnalysisProject.objects.latest("id")
        self.client.post(reverse("studies:name", args=[project.pk]), {"name": "3차 근접", "experiment_design": "colocated", "experiment_note": "간격 15cm", "stabilization_minutes": "60"})
        project.refresh_from_db()
        self.assertEqual((project.experiment_design, project.stabilization_minutes, project.experiment_note), ("colocated", 60, "간격 15cm"))
        self.assertEqual(response.status_code, 302)
