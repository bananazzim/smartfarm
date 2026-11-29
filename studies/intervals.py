"""측정 간격 추정과 시각 정렬 (GSO 4.13).

업로드한 CSV의 측정 간격은 1분·5분·10분·15분·30분·1시간 등 다양할 수 있다. 이 모듈은 다음 원칙으로 간격을 다룬다.

- 측정되지 않은 값을 만들지 않는다. 보간하지 않고, 1시간 자료를 5분 간격으로 늘리지 않는다.
- 센서마다 측정 간격을 따로 추정한다. 분석 격자는 센서 간격 중 가장 촘촘한 값으로 정한다.
  간격이 긴 센서는 자기 측정 시각의 칸에만 값이 있고, 나머지 칸은 결측으로 남는다(채우지 않음).
- 각 관측값은 가장 가까운 격자 시각 하나에만 배정한다. 따라서 한 관측값이 여러 칸에 쓰이지 않는다.
- 격자 시각과의 차이가 "허용 시각 차이"보다 크면 그 관측값은 분석에서 제외하고 이유와 개수를 보고한다.
  기본 허용 시각 차이는 측정 간격의 20%다(5분 → 1분, 1시간 → 12분). 운영 설정이며 통계적 기준이 아니다.
- 격자에서 벗어난 시각이 많으면(격자 일치 비율 90% 미만) "불규칙 간격"으로 보고 판정을 보류한다.
"""
import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

CANDIDATE_MINUTES = (1, 2, 5, 10, 15, 20, 30, 60, 120)
SNAP_RELATIVE = 0.1  # 중앙값 간격이 후보 간격의 ±10% 안이면 그 간격으로 본다.
DEFAULT_TOLERANCE_RATIO = 0.2  # 기본 허용 시각 차이 = 측정 간격의 20%
REGULAR_SHARE = 0.9  # 격자 허용 범위 안에 든 시각이 90% 이상이면 규칙적인 간격으로 본다.


def minutes_label(minutes):
    if minutes is None:
        return "불규칙"
    if minutes >= 60 and minutes % 60 == 0:
        return f"{minutes // 60}시간"
    if minutes < 1:
        return f"{round(minutes * 60)}초"
    return f"{minutes:g}분"


def _snap(seconds):
    if seconds is None or not math.isfinite(seconds) or seconds <= 0:
        return None
    minutes = seconds / 60
    best = min(CANDIDATE_MINUTES, key=lambda item: abs(item - minutes))
    return best if abs(best - minutes) <= best * SNAP_RELATIVE else None


def _epoch_seconds(stamps):
    """시각 → 유닉스 초(float). pandas 버전에 따라 내부 단위(ns·us)가 달라도 같은 값을 낸다."""
    index = pd.DatetimeIndex(stamps)
    if index.tz is not None:
        index = index.tz_localize(None)
    return (index - pd.Timestamp("1970-01-01")).total_seconds().to_numpy(dtype=float)


def _phase_offsets(stamps, minutes):
    """센서 자신의 기록 위상(예: 매 :02분)을 기준으로 한 시각 흔들림(초). 규칙성 판단에만 쓴다."""
    if not len(stamps):
        return np.array([]), 0.0
    period = minutes * 60
    seconds = _epoch_seconds(stamps)
    remainder = (seconds % period).astype(float)
    values, counts = np.unique(np.round(remainder), return_counts=True)
    phase = float(values[np.argmax(counts)])
    delta = np.abs(remainder - phase)
    return np.minimum(delta, period - delta), phase


@dataclass
class SensorInterval:
    sensor: str
    observations: int
    median_seconds: float | None
    minutes: int | None  # 후보 간격으로 맞춘 값. 맞출 수 없으면 None
    on_grid_share: float | None
    regular: bool


@dataclass
class IntervalReport:
    sensors: list = field(default_factory=list)  # [SensorInterval]
    minutes: int | None = None  # 분석 격자 간격(분)
    tolerance_seconds: float = 0.0
    tolerance_source: str = "default"  # default | user
    irregular: bool = False
    mixed: bool = False
    notes: list = field(default_factory=list)

    @property
    def label(self):
        return minutes_label(self.minutes)

    @property
    def freq(self):
        return f"{self.minutes}min"

    def as_dict(self):
        return {
            "minutes": self.minutes,
            "label": self.label,
            "tolerance_seconds": round(self.tolerance_seconds, 1),
            "tolerance_label": _seconds_label(self.tolerance_seconds),
            "tolerance_source": self.tolerance_source,
            "irregular": self.irregular,
            "mixed": self.mixed,
            "notes": list(self.notes),
            "sensors": [
                {
                    "sensor": item.sensor,
                    "observations": item.observations,
                    "median_seconds": None if item.median_seconds is None else round(item.median_seconds, 1),
                    "minutes": item.minutes,
                    "label": minutes_label(item.minutes) if item.minutes else ("관측 1개" if item.observations < 2 else "불규칙"),
                    "on_grid_share": None if item.on_grid_share is None else round(item.on_grid_share, 4),
                    "regular": item.regular,
                }
                for item in self.sensors
            ],
        }


def _seconds_label(seconds):
    if seconds >= 60 and abs(seconds / 60 - round(seconds / 60)) < 1e-9:
        return f"±{round(seconds / 60)}분"
    if seconds >= 60:
        return f"±{seconds / 60:.1f}분"
    return f"±{seconds:g}초"


def detect_intervals(frame, sensors=None, tolerance_minutes=None):
    """센서별 측정 간격, 분석 격자, 허용 시각 차이를 추정한다. 값은 바꾸지 않는다.

    tolerance_minutes: 사용자가 정한 허용 시각 차이(분). 비우면 격자 간격의 20%.
    허용 차이는 격자 간격의 절반을 넘지 않는다(넘어도 가장 가까운 칸 하나에만 배정되므로 의미가 같다).
    """
    sensors = list(sensors) if sensors is not None else sorted(frame["sensor"].unique())
    items = []
    for sensor in sensors:
        stamps = _epoch_seconds(frame.loc[frame["sensor"] == sensor, "timestamp"].dropna().unique())
        stamps = np.unique(stamps)
        median = float(np.median(np.diff(stamps))) if len(stamps) > 1 else None
        if median is not None and median <= 0:
            median = None
        minutes = _snap(median)
        items.append(SensorInterval(sensor=sensor, observations=len(stamps), median_seconds=median, minutes=minutes, on_grid_share=None, regular=False))
    known = [item.minutes for item in items if item.minutes]
    report = IntervalReport(sensors=items)
    if known:
        report.minutes = min(known)
    else:
        medians = [item.median_seconds for item in items if item.median_seconds]
        fallback = _snap(min(medians)) if medians else None
        report.minutes = fallback or 5
        report.irregular = True
    grid = report.minutes
    limit = grid * 60 / 2
    if tolerance_minutes is not None:
        report.tolerance_seconds = min(float(tolerance_minutes) * 60, limit)
        report.tolerance_source = "user"
    else:
        report.tolerance_seconds = grid * 60 * DEFAULT_TOLERANCE_RATIO
    for item in items:
        stamps = frame.loc[frame["sensor"] == item.sensor, "timestamp"].dropna().unique()
        own = item.minutes or grid
        offsets, phase = _phase_offsets(stamps, own)
        own_tolerance = own * 60 * DEFAULT_TOLERANCE_RATIO
        item.on_grid_share = float((offsets <= own_tolerance + 1e-9).mean()) if len(offsets) else None
        item.regular = bool(item.minutes) and item.on_grid_share is not None and item.on_grid_share >= REGULAR_SHARE
        if item.observations >= 2 and not item.regular:
            report.irregular = True
        lag = min(phase % (grid * 60), grid * 60 - phase % (grid * 60))
        if item.regular and lag > report.tolerance_seconds:
            report.notes.append(
                f"{item.sensor}의 기록 시각이 분석 격자({minutes_label(grid)})와 약 {lag / 60:.1f}분 어긋나 있습니다. "
                f"허용 시각 차이({_seconds_label(report.tolerance_seconds)})를 넘는 관측은 다른 센서와 동시 관측으로 보지 않고 제외합니다. "
                "필요하면 고급 설정에서 허용 시각 차이를 바꿀 수 있습니다."
            )
    report.mixed = len(set(known)) > 1
    if report.mixed:
        parts = ", ".join(f"{item.sensor} {minutes_label(item.minutes)}" for item in items if item.minutes)
        report.notes.append(
            f"센서마다 측정 간격이 다릅니다({parts}). 가장 촘촘한 {minutes_label(grid)} 격자로 맞추며, "
            "간격이 긴 센서의 측정 시각에만 비교가 이루어집니다. 빈 칸을 보간하거나 값을 복제하지 않습니다."
        )
    if report.irregular:
        bad = ", ".join(item.sensor for item in items if item.observations >= 2 and not item.regular) or "전체"
        report.notes.append(
            f"측정 시각이 일정한 간격을 따르지 않습니다({bad}). 격자 허용 범위({_seconds_label(report.tolerance_seconds)}) 밖의 관측은 제외하며, "
            "근거가 부족하므로 시간대 판정은 모두 보류합니다. RMSE는 참고값으로만 보세요."
        )
    return report


def assign_to_grid(frame, report):
    """관측값마다 가장 가까운 격자 시각을 붙인다. 허용 범위 밖이면 slot=NaT(제외).

    반환: (frame with 'slot', 제외 정보 dict)
    """
    data = frame.copy()
    nearest = data["timestamp"].dt.round(report.freq)
    offset = (data["timestamp"] - nearest).dt.total_seconds().abs()
    inside = offset <= report.tolerance_seconds + 1e-9
    data["slot"] = nearest.where(inside)
    excluded = data.loc[~inside]
    shifted = int(((offset > 0) & inside).sum())
    info = {
        "outside_rows": int(len(excluded)),
        "outside_by_sensor": {str(key): int(value) for key, value in excluded.groupby("sensor").size().items()},
        "shifted_rows": shifted,
        "max_shift_seconds": float(offset[inside].max()) if inside.any() else 0.0,
    }
    return data, info


def max_points_per_bin(grid_minutes, bin_minutes):
    """하루 기준 구간별 격자 시각 수. 측정 간격이 구간보다 길면 0인 구간이 생긴다."""
    counts = [0] * (24 * 60 // bin_minutes)
    for minute in range(0, 24 * 60, grid_minutes):
        counts[minute // bin_minutes] += 1
    return counts
