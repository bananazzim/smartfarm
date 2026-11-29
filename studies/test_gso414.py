"""GSO 4.14 검증: 기기 편차 보정(offsets)과 타임슬롯 지도(Check Time).

기대값은 종합해설서 3(docs/gso_4_13_report/comprehensive3_2026-11-28)의 독립 계산과 같은 방향이다.
"""
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from . import analysis as engine
from .test_gso4131 import WEEK1, week1
from .tests import FlowMixin

TOL = {"temperature": 0.7, "humidity": 3.0}


class OffsetEngineTests(SimpleTestCase):
    def setUp(self):
        if WEEK1 is None:
            self.skipTest("1주차 CSV 없음")

    def test_no_offsets_is_unchanged(self):
        base = week1(tolerances=TOL)
        same = week1(tolerances=TOL, offsets=None)
        self.assertEqual(base["variables"]["humidity"]["overall"]["rmse"], same["variables"]["humidity"]["overall"]["rmse"])
        self.assertEqual(same["offsets"], {})

    def test_center_offset_shifts_bias(self):
        base = week1(tolerances=TOL)["variables"]["humidity"]["overall"]["bias"]
        moved = week1(tolerances=TOL, offsets={"humidity": {"센서2": 1.0}})
        self.assertAlmostEqual(moved["variables"]["humidity"]["overall"]["bias"], base - 1.0, places=3)
        self.assertEqual(moved["offsets"], {"humidity": {"센서2": 1.0}})

    def test_unknown_sensor_and_blank_are_ignored(self):
        result = week1(tolerances=TOL, offsets={"humidity": {"없는센서": 2.0, "센서1": ""}, "pressure": {"센서1": 1.0}})
        self.assertEqual(result["offsets"], {})

    def test_report3_offsets_remove_dawn_hallucination(self):
        """종합해설서 3 '전체' 편차: 앞 사흘 습도 Hallucination 2·3·6·21시가 모두 사라진다."""
        import datetime as dt
        offsets = {"temperature": {"센서1": -0.0208, "센서2": 0.1042, "센서3": -0.0833}, "humidity": {"센서1": -0.1536, "센서2": 1.0612, "센서3": -0.9076}}
        raw = week1(tolerances=TOL, end_date=dt.date(2026, 11, 20))
        cor = week1(tolerances=TOL, end_date=dt.date(2026, 11, 20), offsets=offsets)
        raw_h = [c["label"] for c in engine.checkmap(raw)[1]["cells"] if c["kind"] == "halluc"]
        cor_h = [c["label"] for c in engine.checkmap(cor)[1]["cells"] if c["kind"] == "halluc"]
        self.assertEqual(raw_h, ["2~3시", "3~4시", "6~7시", "21~22시"])
        self.assertEqual(cor_h, [])
        self.assertLess(cor["variables"]["humidity"]["bins"][2]["cancel_share"], 0.11)
        changes = engine.compare_checkmaps(engine.checkmap(raw), engine.checkmap(cor))
        self.assertTrue(any(ch["label"] == "2~3시" and ch["before"] == "Hallucination Time" for ch in changes))


class CheckmapTests(SimpleTestCase):
    def test_cell_kind_priority(self):
        self.assertEqual(engine.cell_kind({"status": "exceed", "cancel_tier": "dominant"}), "blind")
        self.assertEqual(engine.cell_kind({"status": "within", "cancel_tier": "dominant"}), "halluc")
        self.assertEqual(engine.cell_kind({"status": "within", "cancel_tier": "note"}), "eye")
        self.assertEqual(engine.cell_kind({"status": "hold", "cancel_tier": "dominant"}), "hold")
        self.assertEqual(engine.cell_kind({"status": "caution", "cancel_tier": "none"}), "caution")  # 일부 날짜 초과 = Caution Blind
        self.assertEqual(engine.cell_kind({"status": "caution", "cancel_tier": "dominant"}), "halluc")  # Check Time인 Hallucination이 먼저
        self.assertEqual(engine.CHECK_KINDS["caution"], ("Caution Blind", "CB"))
        one = {"status": "caution", "cancel_tier": "none", "daily": [{"valid": True, "rmse": 1.0}, {"valid": True, "rmse": 0.3}]}
        two = {"status": "caution", "cancel_tier": "none", "daily": [{"valid": True, "rmse": 1.0}, {"valid": True, "rmse": 0.9}, {"valid": False, "rmse": 2.0}]}
        self.assertEqual(engine.cell_kind(one, 0.7), "eye")  # 하루만 넘으면 Eye-opening
        self.assertEqual(engine.cell_kind(two, 0.7), "caution")  # 유효일 2일 이상 넘어야 Caution Blind

    def test_caution_blind_is_counted_but_not_check_time(self):
        result = {"variables": {"temperature": {"key": "temperature", "label": "온도", "unit": "°C", "bins": [
            {"index": 0, "label": "0~1시", "status": "caution", "cancel_tier": "none"},
            {"index": 1, "label": "1~2시", "status": "exceed", "cancel_tier": "none"}]}}}
        row = engine.checkmap(result)[0]
        self.assertEqual((row["blind"], row["halluc"], row["caution"]), (1, 0, 1))

    def test_offsets_from_pairwise(self):
        pairwise = {"variables": {"humidity": {"relative": [{"sensor": "A", "bias_vs_mean": 1.2}, {"sensor": "B", "bias_vs_mean": None}]}}}
        self.assertEqual(engine.offsets_from_pairwise(pairwise), {"humidity": {"A": 1.2}})


class OffsetFlowTests(TestCase, FlowMixin):
    def setUp(self):
        if WEEK1 is None:
            self.skipTest("1주차 CSV 없음")
        self.project, _ = self.complete_project(WEEK1, center="센서2")
        self.url = reverse("studies:analysis", args=[self.project.pk])

    def test_question_and_map_are_shown(self):
        page = self.client.get(self.url)
        self.assertContains(page, "기기 편차를 잰 자료가 있나요?")
        self.assertContains(page, 'data-testid="checkmap-humidity"')
        self.assertContains(page, "Check Time")

    def test_manual_offsets_apply_and_can_be_removed(self):
        self.client.get(self.url)
        response = self.client.post(self.url, {"bin": "60", "action": "offsets", "offset_mode": "manual", "offset_humidity_센서2": "1.06"})
        self.assertEqual(response.status_code, 302)
        self.project.refresh_from_db()
        self.assertEqual(self.project.offsets, {"humidity": {"센서2": 1.06}})
        page = self.client.get(self.url)
        self.assertEqual(page.context["result"]["offsets"], {"humidity": {"센서2": 1.06}})
        self.assertContains(page, 'data-testid="offset-current"')
        self.assertContains(page, 'data-testid="checkmap-raw"')
        self.assertContains(page, 'data-testid="checkmap-toggle"')
        self.client.post(self.url, {"bin": "60", "action": "offsets", "offset_mode": "none"})
        self.project.refresh_from_db()
        self.assertIsNone(self.project.offsets)

    def test_bad_number_is_rejected(self):
        self.client.post(self.url, {"bin": "60", "action": "offsets", "offset_mode": "manual", "offset_humidity_센서2": "abc"})
        self.project.refresh_from_db()
        self.assertIsNone(self.project.offsets)
