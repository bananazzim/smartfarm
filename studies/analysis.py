"""중앙 센서 vs 나머지 N−1개 센서 평균 — 시간 구간별 일치도 분석 (웹 5단계, GSO 4.13).

계산은 measurements.spatial 엔진(align_sensors, deviation_series, _summary)을 그대로 쓴다.
이 모듈은 그 위에 시간 구간(30분·1시간) 집계, 판정, 화면·CSV용 구조를 얹는다.

핵심 비교 (4.12부터)
- 센서 N개(N ≥ 3) 중 중앙 센서 C 1개와, C를 뺀 나머지 N−1개의 산술평균을 비교한다.
    M_other(t) = Σ_{i≠C} S_i(t) / (N−1),   d(t) = C(t) − M_other(t)
    RMSE = √(Σ d² / n),  MAE = Σ|d| / n,  BIAS = Σ d / n   (n = 그 구간의 유효한 동시 관측 시각 수)
- 4.11의 '중앙 포함 N점 평균' 비교값은 (N−1)/N × d(t)라서 참고값으로만 CSV에 남긴다.

GSO 4.13에서 바뀐 점
1) 측정 간격의 범용화: 5분 고정 대신 업로드 자료의 측정 간격(1분~2시간)을 추정해 그 격자로 정렬한다
   (studies.intervals). 보간·복제하지 않으며, 구간별 '하루 최대 관측 수'는 격자 간격과 구간 길이로 계산한다.
   1시간 간격 자료의 30분 분석처럼 측정 시각이 없는 구간은 '관측 없음'으로 표시한다.
2) 센서 간 상쇄·날짜 간 상쇄와 공간적 차이를 RMSE 판정과 분리한다.
     K(t) = mean_i |S_i(t) − C(t)| − |mean_i S_i(t) − C(t)|   (i = 비교 센서, K ≥ 0)
     R(t) = max(전체 N개) − min(전체 N개)                       (중앙 포함 센서 간 범위)
   K > 0이면 비교 센서가 중앙의 양쪽에 있어 개별 차이 일부가 평균에서 사라졌다는 뜻이다(수학적 상쇄).
   K는 작물 위험을 뜻하지 않는다. 범위 R의 허용 기준은 사용자가 따로 정하며, 기준이 없으면 위험 판정을 하지 않는다.
3) 판정은 반올림하지 않은 실제 계산값으로 한다. 화면 표시는 판정 근처에서 자릿수를 늘려 모순처럼 보이지 않게 한다.
4) 구간 이름: 1시간 '1~2시', 30분 '01:00~01:30'. 끝 시각은 포함하지 않는다(01:00 이상 02:00 미만).

판정 원칙
- 온도와 상대습도는 따로 판정한다. 결측도 변수별로 따로 판단한다.
- 연속 관측은 독립 표본이 아니다. 판정 가능 여부는 관측 칸 수가 아니라 유효일 수로 정한다.
  유효일 = 그 구간에 하루 최대 관측 수의 일정 비율(기본 50%) 이상 관측된 날. 운영 설정이며 통계적 기준이 아니다.
- RMSE 계산 가능(n ≥ 1)과 판정 가능(유효일 ≥ min_valid_days)은 구분한다. 보류 구간도 RMSE는 참고값으로 보인다.
- 측정 간격이 불규칙하면 근거가 부족하므로 모든 구간 판정을 보류한다.
- 비교 센서 평균은 온실 전체의 참값이 아니다. 결과는 관측 지점 사이의 일치도다.
"""
import math

import numpy as np
import pandas as pd

from measurements.spatial import VARIABLES, _summary, align_sensors, deviation_series

from .intervals import detect_intervals, max_points_per_bin, minutes_label

ANALYSIS_VERSION = "4.13.1"
LEGACY_SLOT_MINUTES = 5  # 4.12까지의 고정 간격. 사용자가 정한 '관측 수' 기준은 이 간격에서만 그대로 쓴다.
SLOT_MINUTES = LEGACY_SLOT_MINUTES
BIN_OPTIONS = {30: "30분", 60: "1시간"}
DEFAULT_BIN_MINUTES = 60
DEFAULT_VALID_RATIO = 0.5  # 구간당 하루 최대 관측 수 중 이 비율 이상 관측된 날을 유효일로 본다(운영 설정).
LOW_COVERAGE_RATIO = 0.5  # 동시 관측 비율이 이보다 낮으면 경고한다(화면 안내용 기준).
MIN_SENSORS = 3
EPS = 1e-9  # 부동소수 잡음 여유. 판정 정밀도와는 무관한 크기다.
DIFF_UNITS = {"temperature": "°C", "humidity": "%p"}  # 상대습도의 차이는 %p로 표시한다.

STATUS_LABELS = {
    "within": "허용 오차 이내 · 중앙-평균 일치",
    "caution": "구간 RMSE는 이내 · 일부 날짜 초과 · 다지점 확인 권장",
    "exceed": "허용 오차 초과 · 다지점 확인 권장",
    "hold": "유효일 부족 또는 결측 · 판정 보류",
    "unset": "기준 미설정 · 상대 크기만 표시",
    "nodata": "이 측정 간격으로는 관측 시각이 없는 구간",
}
STATUS_SHORT = {"within": "이내", "caution": "주의", "exceed": "초과", "hold": "보류", "unset": "기준 없음", "nodata": "관측 없음"}
RANGE_LABELS = {
    "within": "센서 간 범위 기준 이내",
    "caution": "구간 평균 범위는 이내 · 일부 날짜 초과",
    "exceed": "센서 간 범위 기준 초과",
    "hold": "판정 보류",
    "unset": "범위 기준 미설정 · 값만 표시",
    "nodata": "관측 없음",
}
RANGE_SHORT = {"within": "이내", "caution": "주의", "exceed": "초과", "hold": "보류", "unset": "기준 없음", "nodata": "관측 없음"}

# ---------- 상쇄 경고 (GSO 4.13.1) ----------
# 두 상쇄의 정식 이름. 배지·상세 패널·CSV가 같은 말을 쓴다(4.13 '시간상쇄'·4.13.1 '동시상쇄' → '센서 간 상쇄').
#   센서 간 상쇄 = 같은 시각에 서로 다른 센서들의 편차가 평균 과정에서 상쇄되는 현상(상쇄량 K).
#   날짜 간 상쇄 = 같은 시간대에서 날짜별 평균편차의 방향이 달라 날짜를 통합하는 과정에서 편차가 상쇄되는 현상.
CANCEL_NAMES = {"sync": "센서 간 상쇄", "date": "날짜 간 상쇄"}
CANCEL_FULL = {"sync": "같은 시각에 서로 다른 센서들의 편차가 평균 과정에서 상쇄되는 현상", "date": "같은 시간대에서 날짜별 평균편차의 방향이 달라 날짜를 통합하는 과정에서 편차가 상쇄되는 현상"}
DEFAULT_CANCEL_THRESHOLD = 0.5  # '우세' 경계: 사라진 차이 > 남은 차이. 운영 규칙이며 통계적 기준이 아니다.
CANCEL_NOTE_THRESHOLD = 0.3  # '참고' 단계 하한. 배지 없이 상세 패널·CSV에만 보인다.
CANCEL_TIER_LABELS = {"dominant": "우세", "note": "참고", "none": "없음", "na": "계산 불가"}
# 분해능 주의: 지워진 차이의 크기(센서 간 상쇄 = K 평균, 날짜 간 상쇄 = 유효일 평균편차 크기의 평균)가
# 기록 분해능의 절반보다 작으면 반올림 계단만으로도 생길 수 있다. 경고를 지우지 않고 '분해능 주의'로 낮춰 따로 센다.
RESOLUTION_FRACTION = 0.5

# ---------- 판정 기준 권장 기본값 (GSO 4.13.1) ----------
# 예시 운영 기준이다. 과학적으로 검증된 보편 기준이 아니다.
# 근거(보고서 「GSO 4.13 후속개선 및 검증보고서」 2장): 공간 차이가 0이어도 기기 편차(데이터시트 수준 ±0.3~0.5°C, ±2~3%RH 가정)와
# 정수 기록만으로 생길 수 있는 값의 시뮬레이션 상한, 1주차 실측 분포에서의 판정 구간 수, 문헌의 지점 간 차이 규모.
# 키: 기록 분해능(1.0 = 정수 기록, 0.1 = 소수 첫째 자리 이하). 분해능을 알 수 없으면 정수 기록 값을 쓴다(더 보수적).
RECOMMENDED_CRITERIA = {
    1.0: {"temperature_tolerance": 0.7, "humidity_tolerance": 3.0, "temperature_range_tolerance": 1.5, "humidity_range_tolerance": 5.0},
    0.1: {"temperature_tolerance": 0.5, "humidity_tolerance": 3.0, "temperature_range_tolerance": 1.0, "humidity_range_tolerance": 5.0},
}
CRITERIA_FIELDS = ("temperature_tolerance", "humidity_tolerance", "temperature_range_tolerance", "humidity_range_tolerance")
CRITERIA_VERSION = "4.13.1"
# 기기 편차 없이 정수 반올림만으로 생기는 '중앙 − 2개 평균' 차이의 RMS(독립 균등 반올림 오차 가정): √(1/12 + 1/24) ≈ 0.354 × 분해능.
QUANT_FLOOR = math.sqrt(1 / 12 + 1 / 24)


def recommended_criteria(resolutions):
    """기록 분해능별 권장 기본값과 근거 요약. resolutions: {"temperature": 1.0|0.1|None, "humidity": ...}."""
    values, basis = {}, {}
    for variable, prefix in (("temperature", "temperature"), ("humidity", "humidity")):
        res = resolutions.get(variable)
        table = RECOMMENDED_CRITERIA[0.1] if res is not None and res <= 0.1 + EPS else RECOMMENDED_CRITERIA[1.0]
        for suffix in ("_tolerance", "_range_tolerance"):
            values[prefix + suffix] = table[prefix + suffix]
        basis[variable] = {"resolution": res, "table": "fine" if table is RECOMMENDED_CRITERIA[0.1] else "integer"}
    return {"values": values, "basis": basis, "version": CRITERIA_VERSION}


def resolution_warnings(tolerances, resolutions, units=None):
    """사용자 기준이 기록 분해능으로 설명되는 수준보다 낮으면 알린다(입력은 막지 않는다)."""
    units = units or DIFF_UNITS
    notes = []
    for variable, label in (("temperature", "온도"), ("humidity", "습도")):
        res, tol = resolutions.get(variable), tolerances.get(variable)
        if res and tol is not None and tol < QUANT_FLOOR * res - EPS:
            notes.append(f"{label} RMSE 기준 {tol:g}{units[variable]}은 기록 분해능 {res:g} 단위의 반올림만으로 생기는 차이(약 {QUANT_FLOOR * res:.2f})보다 작습니다. 센서가 같아도 '초과'가 나올 수 있습니다.")
    return notes


def _num(value, digits=6):
    if value is None:
        return None
    value = float(value)
    return round(value, digits) if math.isfinite(value) else None


def judge_text(value, tolerance, digits=2):
    """화면 표시용 문자열. 판정 근처에서는 자릿수를 늘려 '0.60인데 초과' 같은 모순을 막는다.

    판정 자체는 반올림하지 않은 값으로 한다(이 함수는 표시만 담당).
    """
    if value is None:
        return "—"
    value = float(value)
    if tolerance is None:
        return f"{value:.{digits}f}"
    tolerance = float(tolerance)
    if abs(value - tolerance) <= EPS:
        return f"{value:.{digits}f}"
    shown = digits
    while shown < 6:
        rounded = round(value, shown)
        if (rounded > tolerance) == (value > tolerance + EPS) and abs(rounded - tolerance) > EPS:
            break
        shown += 1
    return f"{value:.{shown}f}"


# ---------- 시간 구간 ----------

def parse_bin_minutes(value):
    """요청 값 → 30 또는 60. 알 수 없는 값은 기본(60분)."""
    try:
        value = int(value)
    except (TypeError, ValueError):
        return DEFAULT_BIN_MINUTES
    return value if value in BIN_OPTIONS else DEFAULT_BIN_MINUTES


def slots_per_bin(bin_minutes, grid_minutes=LEGACY_SLOT_MINUTES):
    """규칙적인 격자에서 한 구간·하루의 최대 관측 수(가장 많은 구간 기준)."""
    return max(max_points_per_bin(grid_minutes, bin_minutes))


def default_min_slots(bin_minutes, ratio=DEFAULT_VALID_RATIO, grid_minutes=LEGACY_SLOT_MINUTES):
    return max(1, math.ceil(slots_per_bin(bin_minutes, grid_minutes) * ratio - EPS))


def resolve_min_slots(bin_minutes, *, hourly=None, half_hourly=None):
    """5분 자료에서 4.12 방식의 유효일 관측 수 기준과 출처(하위 호환).

    - hourly: 프로젝트의 1시간 기준(min_slots_per_day). 비면 기본 6.
    - half_hourly: 30분 기준. 비우면 1시간 기준과 같은 비율로 자동 환산(6→3, 8→4).
    반환: (값, "default" | "user" | "derived")
    """
    hourly_default = default_min_slots(60)
    hourly = hourly_default if hourly is None else int(hourly)
    if bin_minutes == 60:
        return min(hourly, slots_per_bin(60)), ("default" if hourly == hourly_default else "user")
    if half_hourly is not None:
        return min(int(half_hourly), slots_per_bin(bin_minutes)), "user"
    derived = max(1, math.ceil(hourly * slots_per_bin(bin_minutes) / slots_per_bin(60) - EPS))
    return min(derived, slots_per_bin(bin_minutes)), ("default" if hourly == hourly_default else "derived")


def resolve_valid_rule(bin_minutes, grid_minutes, *, valid_ratio=None, hourly=None, half_hourly=None):
    """구간별 하루 최대 관측 수와 유효일 기준.

    - valid_ratio(0~1)를 정하면 모든 간격에서 '하루 최대 관측 수 × 비율'을 올림한 값을 쓴다.
    - 정하지 않았고 자료가 5분 간격이면 4.12의 관측 수 기준(min_slots_per_day 등)을 그대로 쓴다.
    - 그 밖의 간격은 기본 비율 50%를 쓴다. 5분 자료의 기본값(1시간 6개·30분 3개)과 같은 규칙이다.
    반환: dict(max_by_bin, min_by_bin, ratio, source)
    """
    maxima = max_points_per_bin(grid_minutes, bin_minutes)
    if valid_ratio is None and grid_minutes == LEGACY_SLOT_MINUTES:
        value, source = resolve_min_slots(bin_minutes, hourly=hourly, half_hourly=half_hourly)
        ratio = value / slots_per_bin(bin_minutes)
        minima = [min(value, top) if top else 0 for top in maxima]
        return {"max_by_bin": maxima, "min_by_bin": minima, "ratio": ratio, "source": source, "count": value}
    ratio = DEFAULT_VALID_RATIO if valid_ratio is None else float(valid_ratio)
    minima = [max(1, math.ceil(top * ratio - EPS)) if top else 0 for top in maxima]
    typical = max(minima) if any(minima) else 0
    return {"max_by_bin": maxima, "min_by_bin": minima, "ratio": ratio, "source": "default" if valid_ratio is None else "user", "count": typical}


def bin_label(index, bin_minutes):
    start = index * bin_minutes
    end = start + bin_minutes
    if bin_minutes == 60:
        return f"{start // 60}~{end // 60}시"
    return f"{start // 60:02d}:{start % 60:02d}~{end // 60:02d}:{end % 60:02d}"


def time_bins(bin_minutes):
    """하루를 나눈 구간 목록. 끝 시각은 포함하지 않는다(01:00 이상 02:00 미만)."""
    items = []
    for index in range(24 * 60 // bin_minutes):
        start = index * bin_minutes
        end = start + bin_minutes
        items.append({
            "index": index,
            "hour": start // 60,
            "minute": start % 60,
            "start": f"{start // 60:02d}:{start % 60:02d}",
            "end": f"{end // 60:02d}:{end % 60:02d}",
            "label": bin_label(index, bin_minutes),
            "short": f"{start // 60}시" if bin_minutes == 60 else f"{start // 60:02d}:{start % 60:02d}",
        })
    return items


def bin_index(stamps, bin_minutes):
    """시각 → 그 날짜 안의 구간 번호. 00:00은 0번(그 날짜의 첫 구간), 23:55는 마지막 구간."""
    stamps = pd.DatetimeIndex(stamps)
    return ((stamps.hour * 60 + stamps.minute) // bin_minutes).to_numpy()


# ---------- 집계 ----------

def _spread(used, group):
    """센서 간 범위 R(t)=최대−최소(중앙 포함 N개 전체). 최대값이 나온 첫 시각과 그때의 최고·최저 센서."""
    if not len(used):
        return {"spread_mean": None, "spread_max": None, "spread_max_at": None, "spread_max_count": 0, "spread_high": None, "spread_low": None}
    spread = used["spread"]
    peak = spread.max()
    at = spread.idxmax()
    row = used.loc[at, group].astype(float)
    same = row[np.isclose(row, row.max())].index.tolist()
    low = row[np.isclose(row, row.min())].index.tolist()
    return {
        "spread_mean": _num(spread.mean()),
        "spread_max": _num(peak),
        "spread_max_at": f"{at:%Y-%m-%d %H:%M}",
        "spread_max_count": int(np.isclose(spread, peak).sum()),
        "spread_high": ", ".join(same) if peak > 0 else None,
        "spread_low": ", ".join(low) if peak > 0 else None,
    }


def cancel_tier(share, threshold=DEFAULT_CANCEL_THRESHOLD):
    """상쇄 비율 → 단계. '우세'는 threshold 초과, '참고'는 30% 초과~threshold 이하(threshold가 30% 이하면 참고 단계 없음).

    경계값은 포함하지 않는다(비율이 정확히 threshold면 우세가 아니다). 판정은 반올림 전 값으로 한다.
    """
    if share is None:
        return "na"
    if share > threshold + EPS:
        return "dominant"
    if threshold > CANCEL_NOTE_THRESHOLD + EPS and share > CANCEL_NOTE_THRESHOLD + EPS:
        return "note"
    return "none"


def _small(size, resolution):
    """지워진 차이의 크기가 기록 분해능 절반보다 작은가(반올림 계단으로도 설명될 수 있는가)."""
    return resolution is not None and size is not None and size < RESOLUTION_FRACTION * resolution - EPS


def _cancellation(used, threshold=DEFAULT_CANCEL_THRESHOLD, resolution=None):
    """같은 시각 비교 센서 사이의 상쇄 K(t)(센서 간 상쇄)를 구간으로 요약한다."""
    if not len(used):
        return {"indiv_mean": None, "cancel_mean": None, "cancel_max": None, "cancel_max_at": None, "cancel_share": None,
                "opposite_slots": 0, "opposite_ratio": None, "cancel_dominant": False, "cancel_tier": "na", "cancel_resolution_caution": False}
    indiv, cancel = used["indiv"], used["cancel"]
    total = float(indiv.sum())
    share = float(cancel.sum()) / total if total > EPS else None
    opposite = int((cancel > EPS).sum())
    tier = cancel_tier(share, threshold)
    return {
        "indiv_mean": _num(indiv.mean()),
        "cancel_mean": _num(cancel.mean()),
        "cancel_max": _num(cancel.max()),
        "cancel_max_at": f"{cancel.idxmax():%Y-%m-%d %H:%M}" if cancel.max() > EPS else None,
        "cancel_share": _num(share, 4),
        "opposite_slots": opposite,
        "opposite_ratio": _num(opposite / len(used), 4),
        # 평균에서 사라진 차이가 남은 차이보다 큰 경우(기본: K 합 > 남은 |d| 합). 수학적 상태이며 위험 판정이 아니다.
        "cancel_dominant": tier == "dominant",
        "cancel_tier": tier,
        "cancel_resolution_caution": tier in {"dominant", "note"} and _small(float(cancel.mean()), resolution),
    }


def _pairs(used, center, others):
    """중앙과 각 비교 센서의 개별 차이(중앙 − 센서). 같은 동시 관측 시각 집합을 쓴다."""
    rows = []
    for sensor in others:
        stats = _summary(used[center] - used[sensor]) if len(used) else {"rmse": None, "mae": None, "bias": None, "max_abs": None}
        rows.append({"sensor": sensor, "rmse": _num(stats["rmse"], 4), "mae": _num(stats["mae"], 4), "bias": _num(stats["bias"], 4), "max_abs": _num(stats["max_abs"], 4)})
    return rows


def _date_cancellation(valid, threshold=DEFAULT_CANCEL_THRESHOLD, resolution=None):
    """날짜 간 상쇄: 유효일별 평균편차의 부호가 엇갈려 구간 평균편차가 0 쪽으로 줄어든 정도.

    센서 간 상쇄(같은 시각, K)와 다른 현상이다. RMSE는 날짜별 제곱오차를 모두 담으므로
    날짜 간 상쇄로 RMSE가 줄지는 않고, 평균편차(BIAS)만 작아 보인다.
      size = mean_d |b_d|,  net = |mean_d b_d|,  share = (size − net) / size   (b_d = 유효일 d의 평균편차, 반올림 전)
    부호가 엇갈리고 share > threshold(기본 0.5)이면 '날짜 간 상쇄 우세'.
    size가 기록 분해능의 절반보다 작으면 '분해능 주의'로 표시한다. b_d는 여러 관측의 평균이라 분해능보다 세밀할 수 있으므로
    값을 무효로 만들지 않고, 크기와 함께 보여 사용자가 판단하게 한다.
    """
    biases = [item["bias_raw"] for item in valid if item.get("bias_raw") is not None]
    mixed = len(biases) >= 2 and any(b > EPS for b in biases) and any(b < -EPS for b in biases)
    size = sum(abs(b) for b in biases) / len(biases) if biases else None
    net = abs(sum(biases) / len(biases)) if biases else None
    share = (size - net) / size if size is not None and size > EPS else None
    tier = cancel_tier(share, threshold) if mixed else ("none" if share is not None or biases else "na")
    return {
        "daily_bias_cancel": mixed,
        "date_cancel_share": _num(share, 4),
        "date_cancel_size": _num(size, 4),
        "date_cancel_net": _num(net, 4),
        "date_cancel_days": len(biases),
        "date_cancel_dominant": tier == "dominant",
        "date_cancel_tier": tier,
        "date_cancel_resolution_caution": tier in {"dominant", "note"} and _small(size, resolution),
    }


def _flags(status, range_status, cancel, date_cancel):
    """별도 확인 배지. ①이 이내·주의·기준 없음일 때만 단다(초과면 이미 ①에서 드러남 → 중복 경고를 만들지 않는다).

    level: "primary" = 별도 확인 필요로 센다. "resolution" = 우세지만 지워진 크기가 분해능 절반 미만이라 '분해능 주의'로 따로 센다.
    """
    flags = []
    if status not in {"within", "caution", "unset"}:
        return flags
    if range_status in {"exceed", "caution"}:
        exceed = range_status == "exceed"
        flags.append({"key": "range", "short": "범위초과" if exceed else "범위주의", "level": "primary",
                      "reason": "센서 간 범위 기준 " + ("초과" if exceed else "일부 날짜 초과")})
    if cancel["cancel_dominant"]:
        small = cancel["cancel_resolution_caution"]
        flags.append({"key": "sync", "short": CANCEL_NAMES["sync"], "level": "resolution" if small else "primary",
                      "reason": f"센서 간 상쇄 우세(사라진 차이 {cancel['cancel_share']:.0%}, K 평균 {cancel['cancel_mean']:.2f})"})
    if date_cancel["date_cancel_dominant"]:
        small = date_cancel["date_cancel_resolution_caution"]
        flags.append({"key": "date", "short": CANCEL_NAMES["date"], "level": "resolution" if small else "primary",
                      "reason": f"날짜 간 상쇄 우세(사라진 편차 {date_cancel['date_cancel_share']:.0%}, 일별 편차 크기 {date_cancel['date_cancel_size']:.2f})"})
    return flags


def _stats(group_frame, center, others, tolerance, min_days, min_slots, *, max_slots=None, range_tolerance=None, judge=True, irregular=False,
           cancel_threshold=DEFAULT_CANCEL_THRESHOLD, resolution=None):
    used = group_frame.loc[group_frame["complete"]]
    core = _summary(used["diff"])
    legacy = _summary(used["diff_legacy"])
    daily = []
    for date, day in used.groupby("date", sort=True):
        day_stats = _summary(day["diff"])
        daily.append({
            "date": f"{date:%Y-%m-%d}",
            "n": int(len(day)),
            "rmse": _num(day_stats["rmse"], 4),
            "rmse_raw": day_stats["rmse"],
            "mae": _num(day_stats["mae"], 4),
            "bias": _num(day_stats["bias"], 4),
            "bias_raw": day_stats["bias"],
            "spread_mean": _num(day["spread"].mean(), 4),
            "spread_raw": float(day["spread"].mean()),
            "valid": len(day) >= max(min_slots, 1),
        })
    valid = [item for item in daily if item["valid"]]
    computable = bool(len(used))
    judgeable = computable and len(valid) >= min_days and not irregular
    rmse_raw = core["rmse"] if computable else None
    spread_raw = float(used["spread"].mean()) if computable else None
    status = range_status = None
    if judge:
        if max_slots == 0:
            status = range_status = "nodata"
        elif not judgeable:
            status = range_status = "hold"
        else:
            if tolerance is None:
                status = "unset"
            elif rmse_raw > tolerance + EPS:  # 반올림하지 않은 실제 값으로 판정
                status = "exceed"
            elif any(item["rmse_raw"] > tolerance + EPS for item in valid):
                status = "caution"
            else:
                status = "within"
            if range_tolerance is None:
                range_status = "unset"
            elif spread_raw > range_tolerance + EPS:
                range_status = "exceed"
            elif any(item["spread_raw"] > range_tolerance + EPS for item in valid):
                range_status = "caution"
            else:
                range_status = "within"
    date_cancel = _date_cancellation(valid, cancel_threshold, resolution)  # 반올림하지 않은 날짜별 평균편차로 판정
    for item in daily:
        item.pop("rmse_raw", None)
        item.pop("spread_raw", None)
        item.pop("bias_raw", None)
    daily_rmse = [item["rmse"] for item in valid]
    cancel = _cancellation(used, cancel_threshold, resolution)
    flags = _flags(status, range_status, cancel, date_cancel) if judge else []
    primary = [flag for flag in flags if flag["level"] == "primary"]
    reasons = [flag["reason"] for flag in flags]
    over = None
    if computable and range_tolerance is not None:
        over = _num(float((used["spread"] > range_tolerance + EPS).mean()), 4)
    return {
        "expected": int(len(group_frame)),
        "max_slots_per_day": max_slots,
        "min_slots": min_slots,
        "n": int(len(used)),
        "excluded": int(len(group_frame) - len(used)),
        "days": len(daily),
        "valid_days": len(valid),
        "computable": computable,
        "judgeable": judgeable,
        "rmse": _num(core["rmse"]),
        "rmse_text": judge_text(rmse_raw, tolerance) if computable else "—",
        "mae": _num(core["mae"]),
        "bias": _num(core["bias"]),
        "max_abs": _num(core["max_abs"]),
        "rmse_legacy": _num(legacy["rmse"]),
        **_spread(used, [center, *others]),
        "spread_text": judge_text(spread_raw, range_tolerance) if computable else "—",
        "spread_over_ratio": over,
        **cancel,
        "pairs": _pairs(used, center, others),
        "center_mean": _num(used[center].mean(), 4) if computable else None,
        "others_mean": _num(used["mean_others"].mean(), 4) if computable else None,
        "daily_rmse_min": min(daily_rmse) if daily_rmse else None,
        "daily_rmse_max": max(daily_rmse) if daily_rmse else None,
        **date_cancel,
        "daily": daily,
        "status": status,
        "status_label": STATUS_LABELS.get(status, ""),
        "status_short": STATUS_SHORT.get(status, ""),
        "range_status": range_status,
        "range_label": RANGE_LABELS.get(range_status, ""),
        "range_short": RANGE_SHORT.get(range_status, ""),
        "spatial_flags": flags,
        "spatial_reasons": reasons,
        "spatial_check": bool(primary),
        "resolution_watch": bool(flags) and not primary,
        # ①이 초과여서 배지를 달지 않았지만 상쇄가 우세했던 경우(중복 경고는 만들지 않되 값은 조회 가능하게 남긴다)
        "cancel_hidden_by_exceed": status == "exceed" and (cancel["cancel_dominant"] or date_cancel["date_cancel_dominant"]),
    }


def _resolution(values):
    values = pd.Series(values).dropna().to_numpy(dtype=float)
    if not len(values):
        return None
    if np.allclose(values, np.round(values)):
        return 1.0
    if np.allclose(values * 10, np.round(values * 10)):
        return 0.1
    return None


def comparison_series(aligned, variable, center, others, bin_minutes):
    """격자 칸별 원시 편차. 중앙과 모든 비교 센서 값이 같은 칸에 있을 때만 complete다."""
    series = deviation_series(aligned, variable, center, others)
    group = [center, *others]
    series["diff"] = series["diff_center_others"]  # 핵심: 중앙 − 나머지 N−1개 평균
    series["diff_legacy"] = series["diff_center_all"]  # 4.11 참고값: 중앙 − 중앙 포함 N개 평균
    series["spread"] = (series[group].max(axis=1) - series[group].min(axis=1)).where(series["complete"])
    # 센서 간 상쇄: K(t) = 개별 차이 크기의 평균 − 평균 차이의 크기 (삼각부등식으로 K ≥ 0)
    individual = series[others].sub(series[center], axis=0).abs().mean(axis=1).where(series["complete"])
    series["indiv"] = individual
    series["cancel"] = (individual - series["diff"].abs()).clip(lower=0).where(series["complete"])
    series["bin"] = bin_index(series.index, bin_minutes)
    return series


def _coverage(aligned, variable, center, others, series):
    """동시 관측 비율과, 혼자 빠져서 시각을 제외시킨 센서."""
    group = [center, *others]
    wide = aligned.values[variable][group]
    expected = len(wide)
    complete = int(series["complete"].sum())
    any_present = wide.notna().any(axis=1)
    blocking = []
    for sensor in group:
        rest = [item for item in group if item != sensor]
        alone = int((wide[sensor].isna() & wide[rest].notna().all(axis=1)).sum())
        missing = int(wide[sensor].isna().sum())
        blocking.append({"sensor": sensor, "missing": missing, "sole_cause": alone})
    blocking.sort(key=lambda item: (-item["missing"], item["sensor"]))
    return {
        "expected": expected,
        "complete": complete,
        "excluded": expected - complete,
        "partial": int((any_present & ~series["complete"]).sum()),
        "empty": int((~any_present).sum()),
        "ratio": round(complete / expected, 4) if expected else 0.0,
        "by_sensor": blocking,
    }


def _exclusion_reasons(coverage, alignment, duplicate_rows):
    """제외된 측정값의 수와 이유(사용자 확인용)."""
    reasons = []
    if alignment.get("outside_rows"):
        reasons.append({"reason": "허용 시각 차이 밖(격자와 맞지 않음)", "unit": "행", "count": alignment["outside_rows"]})
    if coverage["partial"]:
        reasons.append({"reason": "일부 센서만 기록한 칸(동시 관측 아님)", "unit": "칸", "count": coverage["partial"]})
    if coverage["empty"]:
        reasons.append({"reason": "모든 센서가 비어 있는 칸(측정 공백)", "unit": "칸", "count": coverage["empty"]})
    if duplicate_rows:
        reasons.append({"reason": "같은 센서·같은 칸 중복(평균으로 합침, 버리지 않음)", "unit": "행", "count": duplicate_rows})
    return reasons


def run(dataset, period, *, center, others, data_kind, tolerances, bin_minutes=DEFAULT_BIN_MINUTES, min_valid_days=2,
        min_slots_per_day=None, min_slots_half_hour=None, start_date=None, end_date=None,
        valid_ratio=None, align_tolerance_minutes=None, range_tolerances=None, cancel_threshold=None, offsets=None):
    """한 분석 기간·한 센서 구성·한 분석 단위의 구간별 결과.

    cancel_threshold: 센서 간 상쇄·날짜 간 상쇄 '우세' 경계(0~1). 비우면 0.5.
    offsets: 기기 편차 보정값 {변수: {센서: 편차}}. 근접 배치(병치)에서 잰 '센서 − 같은 시각 센서 평균'의 기간 평균이다.
             정렬된 값에서 센서별로 빼고 계산한다(교정이 아니라 상대 편차 빼기). None이면 지금과 같다.
    """
    bin_minutes = parse_bin_minutes(bin_minutes)
    cancel_threshold = DEFAULT_CANCEL_THRESHOLD if cancel_threshold is None else float(cancel_threshold)
    range_tolerances = range_tolerances or {}
    others = [sensor for sensor in dict.fromkeys(others)]
    if center in others:
        raise ValueError("중앙 센서는 비교 센서에 넣을 수 없습니다.")
    if len(others) < MIN_SENSORS - 1:
        raise ValueError(f"중앙 센서 외에 비교 센서가 {MIN_SENSORS - 1}개 이상 필요합니다(총 {MIN_SENSORS}개 이상). 4단계에서 분석에 포함할 센서를 확인해 주세요.")
    frame = dataset.period_frame(period)
    if start_date:
        frame = frame.loc[frame["timestamp"] >= pd.Timestamp(start_date)]
    if end_date:
        frame = frame.loc[frame["timestamp"] < pd.Timestamp(end_date) + pd.Timedelta(days=1)]
    group = [center, *others]
    frame = frame.loc[frame["sensor"].isin(group)]
    if frame.empty:
        raise ValueError("선택한 날짜 범위에 측정 행이 없습니다. 분석 기간을 다시 확인해 주세요.")
    grid = detect_intervals(frame, group, tolerance_minutes=align_tolerance_minutes)
    aligned = align_sensors(frame, group, expected_source=data_kind, grid=grid)
    applied = apply_offsets(aligned, offsets)
    rule = resolve_valid_rule(bin_minutes, grid.minutes, valid_ratio=valid_ratio, hourly=min_slots_per_day, half_hourly=min_slots_half_hour)
    bins = time_bins(bin_minutes)
    empty_bins = [index for index, top in enumerate(rule["max_by_bin"]) if top == 0]
    result = {
        "version": ANALYSIS_VERSION,
        "center": center,
        "others": others,
        "point_count": len(group),
        "others_count": len(others),
        "legacy_ratio": len(others) / len(group),
        "comparison": f"중앙 {center} vs 나머지 {len(others)}개 센서 평균(중앙 제외)",
        "bin_minutes": bin_minutes,
        "bin_label": BIN_OPTIONS[bin_minutes],
        "bin_count": len(bins),
        "slots_per_bin": max(rule["max_by_bin"]),
        "bins": bins,
        "interval": grid.as_dict(),
        "interval_minutes": grid.minutes,
        "interval_label": grid.label,
        "irregular": grid.irregular,
        "empty_bins": empty_bins,
        "start": f"{aligned.slots.min():%Y-%m-%d %H:%M}",
        "end": f"{aligned.slots.max():%Y-%m-%d %H:%M}",
        "expected_slots": int(len(aligned.slots)),
        "freq": aligned.freq,
        "notes": [*grid.notes, *aligned.notes],
        "missing": aligned.missing.to_dict("records"),
        "min_valid_days": min_valid_days,
        "min_slots": rule["count"],
        "min_slots_by_bin": rule["min_by_bin"],
        "max_slots_by_bin": rule["max_by_bin"],
        "valid_ratio": rule["ratio"],
        "min_slots_source": rule["source"],
        "range_tolerances": dict(range_tolerances),
        "cancel_threshold": cancel_threshold,
        "cancel_note_threshold": CANCEL_NOTE_THRESHOLD if cancel_threshold > CANCEL_NOTE_THRESHOLD + EPS else None,
        "warnings": [],
        "variables": {},
        "timeseries": {"stamps": [f"{stamp:%Y-%m-%dT%H:%M}" for stamp in aligned.slots]},
        "offsets": applied,
    }
    if grid.minutes >= bin_minutes:
        result["warnings"].append(
            f"측정 간격({grid.label})이 분석 단위({BIN_OPTIONS[bin_minutes]})와 같거나 깁니다. 각 구간에는 하루 최대 {result['slots_per_bin']}개 관측뿐이며"
            + (f", 측정 시각이 없는 {len(empty_bins)}개 구간은 '관측 없음'으로 표시합니다(값을 만들어 채우지 않음)." if empty_bins else ".")
            + (" 30분 분석은 1시간 분석보다 새로운 정보를 주지 않으니 1시간 단위로 보기를 권합니다." if bin_minutes == 30 else "")
        )
    resolutions = {variable: _resolution(frame[variable]) for variable in VARIABLES}
    result["resolutions"] = resolutions
    result["recommended"] = recommended_criteria(resolutions)
    result["warnings"].extend(resolution_warnings(tolerances, resolutions))
    for variable, meta in VARIABLES.items():
        tolerance = tolerances.get(variable)
        range_tolerance = range_tolerances.get(variable)
        resolution = resolutions[variable]
        series = comparison_series(aligned, variable, center, others, bin_minutes)
        items = []
        for spec in bins:
            index = spec["index"]
            stats = _stats(series.loc[series["bin"] == index], center, others, tolerance, min_valid_days, rule["min_by_bin"][index],
                           max_slots=rule["max_by_bin"][index], range_tolerance=range_tolerance, irregular=grid.irregular,
                           cancel_threshold=cancel_threshold, resolution=resolution)
            items.append({**spec, **stats})
        overall = _stats(series, center, others, tolerance, min_valid_days, 1, judge=False, cancel_threshold=cancel_threshold, resolution=resolution)
        ranked_pool = [item for item in items if item["status"] not in {"hold", "nodata"} and item["rmse"] is not None]
        peak = max(item["rmse"] for item in ranked_pool) if ranked_pool else None
        for item in items:
            item["relative"] = round(item["rmse"] / peak, 4) if peak and item in ranked_pool else None
        used = series.loc[series["complete"]]
        check = used["diff_legacy"] - result["legacy_ratio"] * used["diff"]
        if tolerance is None:
            ranked = sorted(ranked_pool, key=lambda item: (-item["rmse"], item["index"]))
            attention = [{"index": item["index"], "label": item["label"], "start": item["start"], "rmse": item["rmse"], "rmse_text": item["rmse_text"], "status": "relative"} for item in ranked[:3]]
        else:
            attention = [{"index": item["index"], "label": item["label"], "start": item["start"], "rmse": item["rmse"], "rmse_text": item["rmse_text"], "status": item["status"]} for item in items if item["status"] in {"exceed", "caution"}]
        spatial = [{"index": item["index"], "label": item["label"], "reasons": item["spatial_reasons"], "flags": item["spatial_flags"], "spread_text": item["spread_text"], "cancel_share": item["cancel_share"], "status": item["status"]} for item in items if item["spatial_check"]]
        watch = [{"index": item["index"], "label": item["label"], "flags": item["spatial_flags"], "status": item["status"]} for item in items if item["resolution_watch"]]
        notes = [{"index": item["index"], "label": item["label"], "sync": item["cancel_tier"] == "note", "date": item["date_cancel_tier"] == "note"}
                 for item in items if item["status"] in {"within", "caution", "unset"} and "note" in {item["cancel_tier"], item["date_cancel_tier"]}]
        counts = {key: sum(1 for item in items if item["status"] == key) for key in STATUS_SHORT}
        range_counts = {key: sum(1 for item in items if item["range_status"] == key) for key in RANGE_SHORT}
        coverage = _coverage(aligned, variable, center, others, series)
        if coverage["expected"] and coverage["ratio"] < LOW_COVERAGE_RATIO:
            worst = ", ".join(f"{item['sensor']} 결측 {item['missing']}칸" for item in coverage["by_sensor"][:3] if item["missing"])
            result["warnings"].append(
                f"{meta['label']}: 중앙과 비교 센서 {len(others)}개가 모두 값을 기록한 {grid.label} 칸이 {coverage['complete']}/{coverage['expected']}칸({coverage['ratio']:.0%})뿐입니다. "
                f"센서가 많거나 측정 간격이 서로 다를수록 제외되는 시각이 늘어납니다({worst or '결측 센서 없음'}). 결과 해석에 주의하세요."
            )
        result["variables"][variable] = {
            "key": variable,
            "label": meta["label"],
            "unit": DIFF_UNITS.get(variable, meta["unit"]),
            "tolerance": tolerance,
            "range_tolerance": range_tolerance,
            "bins": items,
            "overall": overall,
            "peak_rmse": peak,
            "attention": attention,
            "spatial": spatial,
            "resolution_watch": watch,
            "cancel_notes": notes,
            "status_counts": counts,
            "range_counts": range_counts,
            "hold_bins": [item["index"] for item in items if item["status"] == "hold"],
            "complete_slots": coverage["complete"],
            "excluded_slots": coverage["excluded"],
            "coverage": coverage,
            "exclusions": _exclusion_reasons(coverage, aligned.alignment, aligned.duplicate_rows),
            "legacy_identity_max_error": float(check.abs().max()) if len(check) else None,
            "resolution": resolution,
        }
        ts = result["timeseries"].setdefault(variable, {})
        for sensor in group:
            ts[sensor] = [_num(value, 3) for value in series[sensor]]
        ts["mean_others"] = [_num(value, 4) for value in series["mean_others"]]
        ts["diff"] = [_num(value, 4) for value in series["diff"]]
        ts["spread"] = [_num(value, 3) for value in series["spread"]]
        ts["cancel"] = [_num(value, 4) for value in series["cancel"]]
    return result


# ---------- 기기 편차 보정 · 타임슬롯 지도 ----------

def apply_offsets(aligned, offsets):
    """정렬된 값에서 센서별 기기 편차를 뺀다(제자리 수정). 실제로 뺀 값만 {변수: {센서: 편차}}로 돌려준다."""
    applied = {}
    for variable, per_sensor in (offsets or {}).items():
        wide = aligned.values.get(variable)
        if wide is None:
            continue
        for sensor, value in (per_sensor or {}).items():
            if sensor not in wide.columns or value in (None, ""):
                continue
            value = float(value)
            if abs(value) <= EPS:
                continue
            wide[sensor] = wide[sensor] - value
            applied.setdefault(variable, {})[sensor] = round(value, 4)
    return applied


def offsets_from_pairwise(pairwise):
    """근접 배치 결과(pairwise_offsets)에서 센서별 편차 = '센서 − 같은 시각 센서 평균'의 기간 평균을 꺼낸다."""
    out = {}
    for variable, item in (pairwise or {}).get("variables", {}).items():
        values = {row["sensor"]: row["bias_vs_mean"] for row in item.get("relative", []) if row.get("bias_vs_mean") is not None}
        if values:
            out[variable] = values
    return out


CHECK_KINDS = {"blind": ("Blind Time", "B"), "halluc": ("Hallucination Time", "H"), "caution": ("Caution Blind", "CB"),
               "eye": ("Eye-opening Time", ""), "hold": ("판정 보류", "·")}


CAUTION_MIN_DAYS = 2  # Caution Blind: 기준을 넘은 유효일이 이만큼 이상일 때만(하루짜리는 1°C 반올림에도 흔들려 너무 잦다)


def over_days(item, tolerance):
    """그 구간에서 날짜별 RMSE가 기준을 넘은 유효일 수."""
    if tolerance is None:
        return None
    return sum(1 for day in item.get("daily") or [] if day.get("valid") and day.get("rmse") is not None and day["rmse"] > tolerance + EPS)


def cell_kind(item, tolerance=None):
    """한 구간의 팀 용어 판정.

    Blind = RMSE 기준 초과 · Hallucination = 센서 간 상쇄율이 '우세' 경계 초과 ·
    Caution Blind = 구간 RMSE는 이내지만 기준을 넘은 유효일이 CAUTION_MIN_DAYS일 이상(엔진 '주의' 중) · 나머지는 Eye-opening.
    Check Time은 Blind + Hallucination이다. Caution Blind는 Check Time에 넣지 않고 따로 센다.
    """
    if item.get("status") in {"hold", "nodata"}:
        return "hold"
    if item.get("status") == "exceed":
        return "blind"
    if item.get("cancel_tier") == "dominant":
        return "halluc"
    if item.get("status") == "caution":
        days = over_days(item, tolerance)
        if days is None or days >= CAUTION_MIN_DAYS:
            return "caution"
    return "eye"


def checkmap(result):
    """타임슬롯 지도: 변수마다 구간 칸 목록. Check Time = Blind + Hallucination."""
    rows = []
    for variable in result["variables"].values():
        cells = []
        for item in variable["bins"]:
            kind = cell_kind(item, variable.get("tolerance"))
            cells.append({"index": item["index"], "label": item["label"], "hour": item.get("hour"), "kind": kind, "mark": CHECK_KINDS[kind][1],
                          "name": CHECK_KINDS[kind][0], "rmse_text": item.get("rmse_text"), "cancel_share": item.get("cancel_share"),
                          "over_days": over_days(item, variable.get("tolerance"))})
        rows.append({"key": variable["key"], "label": variable["label"], "unit": variable["unit"], "cells": cells,
                     "blind": sum(c["kind"] == "blind" for c in cells), "halluc": sum(c["kind"] == "halluc" for c in cells),
                     "caution": sum(c["kind"] == "caution" for c in cells)})
    return rows


def compare_checkmaps(before, after):
    """보정 전·후 지도에서 판정이 바뀐 칸."""
    changes = []
    for row_b, row_a in zip(before, after):
        for cell_b, cell_a in zip(row_b["cells"], row_a["cells"]):
            if cell_b["kind"] != cell_a["kind"]:
                changes.append({"variable": row_b["label"], "label": cell_b["label"], "before": cell_b["name"], "after": cell_a["name"],
                                "key": row_b["key"], "index": cell_b["index"]})
    return changes


# ---------- 근접 배치(기기 편차 확인) 실험 ----------

def pairwise_offsets(dataset, period, sensors, *, data_kind, skip_minutes=0, start_date=None, end_date=None, align_tolerance_minutes=None):
    """같은 높이·근접 위치에 둔 센서들의 쌍별 차이(기기 간 상대 편차).

    공간 차이 분석과 섞지 않는다. 중앙·비교의 구분 없이 모든 센서 쌍(A−B)을 같은 시각끼리 비교한다.
    - 평균편차(bias): 한쪽이 늘 높게 재는 체계적 편차. 나중에 공간 분석에서 빼 볼 후보값이다(교정 아님).
    - 표준편차(sd): 체계적 편차를 뺀 뒤 남는 흔들림.  RMSE² = bias² + sd²(모표준편차 기준)로 둘을 나눠 본다.
    - MAE: 차이 크기의 평균. 정수 기록에서는 '같은 값 비율'과 함께 읽는다.
    - 분포: 차이값별 칸 수. 정수 기록이면 계단 모양이 그대로 보인다.
    기준 계측기가 없으므로 어느 센서가 맞는지는 알 수 없다(절대 정확도·정식 교정이 아님).
    skip_minutes: 배치 직후 안정화 시간(분). 기간 시작부터 이 시간 동안의 관측은 쓰지 않는다.
    """
    sensors = list(dict.fromkeys(sensors))
    if len(sensors) < 2:
        raise ValueError("기기 편차 비교에는 센서가 2개 이상 필요합니다.")
    frame = dataset.period_frame(period)
    if start_date:
        frame = frame.loc[frame["timestamp"] >= pd.Timestamp(start_date)]
    if end_date:
        frame = frame.loc[frame["timestamp"] < pd.Timestamp(end_date) + pd.Timedelta(days=1)]
    frame = frame.loc[frame["sensor"].isin(sensors)]
    if frame.empty:
        raise ValueError("선택한 날짜 범위에 측정 행이 없습니다.")
    first = frame["timestamp"].min()
    skipped = 0
    if skip_minutes:
        cut = first + pd.Timedelta(minutes=float(skip_minutes))
        skipped = int((frame["timestamp"] < cut).sum())
        frame = frame.loc[frame["timestamp"] >= cut]
        if frame.empty:
            raise ValueError("안정화 제외 시간이 관측 기간보다 깁니다.")
    grid = detect_intervals(frame, sensors, tolerance_minutes=align_tolerance_minutes)
    aligned = align_sensors(frame, sensors, expected_source=data_kind, grid=grid)
    out = {"sensors": sensors, "interval_label": grid.label, "skip_minutes": skip_minutes or 0, "skipped_rows": skipped,
           "start": f"{aligned.slots.min():%Y-%m-%d %H:%M}", "end": f"{aligned.slots.max():%Y-%m-%d %H:%M}", "variables": {}}
    for variable, meta in VARIABLES.items():
        wide = aligned.values[variable][sensors]
        complete = wide.dropna()
        resolution = _resolution(frame[variable])
        pairs = []
        for i, a in enumerate(sensors):
            for b in sensors[i + 1:]:
                diff = (complete[a] - complete[b]).astype(float)
                n = int(len(diff))
                if not n:
                    pairs.append({"a": a, "b": b, "n": 0})
                    continue
                values = diff.round(3).value_counts().sort_index()
                daily = [{"date": f"{date:%Y-%m-%d}", "n": int(len(day)), "bias": _num(day.mean(), 4)} for date, day in diff.groupby(diff.index.normalize())]
                pairs.append({
                    "a": a, "b": b, "n": n,
                    "bias": _num(diff.mean(), 4), "mae": _num(diff.abs().mean(), 4), "rmse": _num(math.sqrt(float((diff ** 2).mean())), 4),
                    "sd": _num(diff.std(ddof=0), 4), "max_abs": _num(diff.abs().max(), 4),
                    "same_share": _num(float((diff.abs() <= EPS).mean()), 4),
                    "within_step_share": _num(float((diff.abs() <= (resolution or 0) + EPS).mean()), 4) if resolution else None,
                    "p05": _num(diff.quantile(0.05), 3), "p50": _num(diff.quantile(0.5), 3), "p95": _num(diff.quantile(0.95), 3),
                    "distribution": [{"value": _num(value, 3), "count": int(count)} for value, count in values.items()],
                    "distribution_compact": len(values) <= 9,
                    "daily": daily,
                })
        mean_all = complete.mean(axis=1)
        relative = [{"sensor": s, "bias_vs_mean": _num((complete[s] - mean_all).mean(), 4) if len(complete) else None} for s in sensors]
        out["variables"][variable] = {"label": meta["label"], "unit": DIFF_UNITS.get(variable, meta["unit"]), "resolution": resolution,
                                      "complete": int(len(complete)), "expected": int(len(wide)), "pairs": pairs, "relative": relative}
    return out


def pairwise_table(result):
    rows = []
    for variable in result["variables"].values():
        for pair in variable["pairs"]:
            rows.append({
                "분석": "근접 배치 기기 간 상대 편차(공간 분석 아님)", "변수": variable["label"], "단위": variable["unit"],
                "쌍(A-B)": f"{pair['a']}-{pair['b']}", "관측수_n": pair["n"], "평균편차(A-B)": pair.get("bias"), "MAE": pair.get("mae"),
                "RMSE": pair.get("rmse"), "표준편차": pair.get("sd"), "최대절대차이": pair.get("max_abs"), "같은값_비율": pair.get("same_share"),
                "차이분포(값:칸수)": "; ".join(f"{item['value']:g}:{item['count']}" for item in pair.get("distribution", [])),
                "날짜별_평균편차": "; ".join(f"{item['date']} {item['bias']:+.3f}(n{item['n']})" for item in pair.get("daily", [])),
                "기록분해능": variable["resolution"], "안정화제외(분)": result["skip_minutes"], "측정간격": result["interval_label"],
            })
    return pd.DataFrame(rows)


# ---------- CSV ----------

def _meta_columns(result):
    return {
        "분석버전": f"GSO {result['version']}",
        "분석단위": result["bin_label"],
        "측정간격": result["interval_label"],
        "비교기준": f"중앙 vs 나머지 {result['others_count']}개 평균(중앙 제외)",
        "중앙센서": result["center"],
        "비교센서": "; ".join(result["others"]),
    }


def _flag_text(flag):
    """CSV 표시값. 상쇄 배지는 이유 문장이 이미 이름으로 시작하므로 그대로 쓰고(예: '센서 간 상쇄 우세(…)'), 범위 배지는 '범위초과(이유)'."""
    return flag["reason"] if flag["key"] in {"sync", "date"} else f"{flag['short']}({flag['reason']})"


def bin_table(result):
    """시간 구간별 결과 CSV(온도·습도 세로로 이어 붙임). 각 행에 분석 단위·측정 간격·비교 기준을 함께 적는다."""
    rest = result["others_count"]
    meta = _meta_columns(result)
    rows = []
    for variable in result["variables"].values():
        unit = variable["unit"]
        for item in [*variable["bins"], {**variable["overall"], "label": "전체", "start": "", "end": ""}]:
            whole = item["label"] == "전체"
            row = {
                **meta,
                "변수": variable["label"],
                "단위": unit,
                "구간": item["label"],
                "구간시작(포함)": item["start"],
                "구간끝(미포함)": item["end"],
                "구간당_하루최대관측수": "" if whole else item["max_slots_per_day"],
                "유효일기준_하루관측수": "" if whole else item["min_slots"],
                "판정최소유효일": result["min_valid_days"],
                "기대_칸수": item["expected"],
                "관측수_n": item["n"],
                "제외_칸수": item["excluded"],
                "관측일수": item["days"],
                "유효일수": item["valid_days"],
                "RMSE계산가능": "예" if item["computable"] else "아니오",
                "판정가능": "" if whole else ("예" if item["judgeable"] else "아니오"),
                f"일치도RMSE_중앙vs나머지{rest}개평균({unit})": item["rmse"],
                f"MAE_중앙vs나머지{rest}개평균({unit})": item["mae"],
                f"평균편차_중앙-나머지{rest}개평균({unit})": item["bias"],
                f"최대절대차이_중앙-나머지{rest}개평균({unit})": item["max_abs"],
                f"평균_센서간범위R({unit})": item["spread_mean"],
                f"최대_센서간범위R({unit})": item["spread_max"],
                "최대범위_발생시각(최초)": item["spread_max_at"],
                "최대범위_같은값횟수": item["spread_max_count"],
                "최대범위_최고센서": item["spread_high"],
                "최대범위_최저센서": item["spread_low"],
                f"평균_개별차이크기({unit})": item["indiv_mean"],
                f"평균_상쇄량K({unit})": item["cancel_mean"],
                "센서 간 상쇄_비율(K합/개별차이합)": item["cancel_share"],
                "센서 간 상쇄_양쪽분산칸수(K>0)": item["opposite_slots"],
                "센서 간 상쇄_단계(같은 시각)": "" if whole else CANCEL_TIER_LABELS[item["cancel_tier"]],
                "센서 간 상쇄_분해능주의": "" if whole else ("예" if item["cancel_resolution_caution"] else "아니오"),
                "날짜 간 상쇄_부호엇갈림": "" if whole else ("예" if item["daily_bias_cancel"] else "아니오"),
                "날짜 간 상쇄_비율(사라진편차/일별편차크기)": "" if whole else item["date_cancel_share"],
                f"날짜 간 상쇄_일별편차크기평균({unit})": "" if whole else item["date_cancel_size"],
                f"날짜 간 상쇄_남은편차({unit})": "" if whole else item["date_cancel_net"],
                "날짜 간 상쇄_유효일수": "" if whole else item["date_cancel_days"],
                "날짜 간 상쇄_단계(같은 시간대)": "" if whole else CANCEL_TIER_LABELS[item["date_cancel_tier"]],
                "날짜 간 상쇄_분해능주의": "" if whole else ("예" if item["date_cancel_resolution_caution"] else "아니오"),
                "상쇄_우세기준(%)": round(result["cancel_threshold"] * 100, 2),
                "상쇄_배지생략(①초과)": "" if whole else ("예" if item["cancel_hidden_by_exceed"] else "아니오"),
            }
            for pair in item["pairs"]:
                row[f"RMSE_중앙-{pair['sensor']}({unit})"] = pair["rmse"]
                row[f"평균편차_중앙-{pair['sensor']}({unit})"] = pair["bias"]
            row.update({
                f"일별RMSE_최소({unit})": item["daily_rmse_min"],
                f"일별RMSE_최대({unit})": item["daily_rmse_max"],
                f"허용오차_RMSE({unit})": variable["tolerance"],
                "판정_중앙평균일치도": item.get("status_label") or "",
                f"허용기준_센서간범위({unit})": variable["range_tolerance"],
                "판정_공간적차이": item.get("range_label") or "",
                "공간적차이_별도확인": "" if whole else "; ".join(_flag_text(f) for f in item.get("spatial_flags") or [] if f["level"] == "primary"),
                "공간적차이_분해능주의": "" if whole else "; ".join(_flag_text(f) for f in item.get("spatial_flags") or [] if f["level"] == "resolution"),
                f"참고_4.11방식RMSE_중앙vs중앙포함{result['point_count']}개평균({unit})": item["rmse_legacy"],
            })
            rows.append(row)
    return pd.DataFrame(rows)


hourly_table = bin_table  # 4.11 이름 호환


def timeseries_table(result):
    rest = result["others_count"]
    stamps = pd.DatetimeIndex(result["timeseries"]["stamps"])
    bins = result["bins"]
    table = pd.DataFrame({
        "시각": stamps.strftime("%Y-%m-%d %H:%M"),
        "날짜": stamps.strftime("%Y-%m-%d"),
        f"구간({result['bin_label']})": [bins[index]["label"] for index in bin_index(stamps, result["bin_minutes"])],
    })
    for key, value in _meta_columns(result).items():
        if key in {"분석버전", "비교기준", "측정간격"}:
            table[key] = value
    for variable in result["variables"].values():
        unit = variable["unit"]
        ts = result["timeseries"][variable["key"]]
        for sensor in [result["center"], *result["others"]]:
            role = "중앙" if sensor == result["center"] else "비교"
            table[f"{variable['label']}_{sensor}[{role}]({unit})"] = ts[sensor]
        table[f"{variable['label']}_나머지{rest}개평균({unit})"] = ts["mean_others"]
        table[f"{variable['label']}_차이_중앙-나머지{rest}개평균({unit})"] = ts["diff"]
        table[f"{variable['label']}_센서간범위R({unit})"] = ts["spread"]
        table[f"{variable['label']}_상쇄량K({unit})"] = ts["cancel"]
        table[f"{variable['label']}_분석포함"] = ["포함" if value is not None else "제외(동시 관측 아님)" for value in ts["diff"]]
    return table
