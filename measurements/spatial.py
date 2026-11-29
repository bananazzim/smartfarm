"""중앙 센서와 다지점 평균의 시간대별 차이 분석 엔진 (연구 1단계).

GSO 4.12부터 핵심 지표는 중앙 센서 vs 나머지 N−1개 센서 평균(중앙 제외)의 RMSE다(diff_center_others).
중앙 vs 전체(중앙 포함) 평균(diff_center_all, CSV의 "3점평균" 열)은 4.11 방식 참고값으로만 남긴다.
웹 분석(studies.analysis)은 이 모듈의 정렬·결측 처리(align_sensors, deviation_series)를 그대로 쓴다.
CLI 출력 열 이름은 기존 결과와의 호환을 위해 바꾸지 않았다.

원칙
- 온도와 상대습도는 각각 계산하며 서로 다른 단위를 합산하지 않는다.
- 다지점 평균을 온실 전체의 참값으로 가정하지 않는다. 결과는 "지점 간 차이"다.
- 샘플(DEMO) 데이터가 섞이면 분석을 거부한다.
- 결측 시각·값은 보간하지 않는다. 같은 시각에 모든 센서 값이 있는 슬롯만 사용하고,
  제외한 슬롯 수를 함께 보고한다.
- 중앙 센서가 3점 평균에 포함되므로 센서가 k개일 때
  (중앙 − 전체평균) = (k−1)/k × (중앙 − 나머지평균)이 항상 성립한다(3개면 2/3).
  두 RMSE는 독립된 결과가 아니며, 이 관계를 결과 요약에 함께 기록한다.
"""
from dataclasses import dataclass, field
from itertools import combinations

import numpy as np
import pandas as pd

from optimization.engine import _metrics

MEASURED = "measured"
VARIABLES = {
    "temperature": {"label": "온도", "unit": "°C"},
    "humidity": {"label": "상대습도", "unit": "%"},
}
DEFAULT_FREQ = "5min"


@dataclass
class AlignedData:
    """시각 슬롯(행) × 센서(열)로 정렬한 실측값."""

    slots: pd.DatetimeIndex
    values: dict  # variable -> DataFrame(slot x sensor), 결측은 NaN
    sensors: list
    locations: dict  # sensor -> 위치 문자열
    freq: str
    missing: pd.DataFrame
    notes: list = field(default_factory=list)


def ensure_measured(frame, expected=MEASURED):
    """한 분석에는 한 종류의 출처만 허용한다. 기본은 실측(measured)만.

    웹 분석 프로젝트가 DEMO로 표시된 경우에만 expected="demo"로 호출하며, 이때도 실측과 섞이면 거부한다.
    """
    if "source" not in frame.columns:
        raise ValueError("데이터 출처(source) 열이 없어 실측 여부를 확인할 수 없습니다.")
    sources = set(frame["source"].dropna().astype(str))
    if sources != {expected}:
        label = "실측(measured)" if expected == MEASURED else f"{expected}"
        raise ValueError(f"{label} 데이터만 분석합니다. 포함된 출처: {', '.join(sorted(sources)) or '없음'}")


def detect_center(frame):
    """위치에 '중앙'이 들어간 센서가 정확히 하나면 그 센서를 중앙 센서로 본다."""
    if "location" not in frame.columns:
        return None
    pairs = frame[["sensor", "location"]].drop_duplicates()
    centers = sorted(set(pairs.loc[pairs["location"].astype(str).str.contains("중앙"), "sensor"]))
    return centers[0] if len(centers) == 1 else None


def align_sensors(frame, sensors, *, freq=DEFAULT_FREQ, start=None, end=None, expected_source=MEASURED, grid=None):
    """센서별 측정을 같은 시각 슬롯으로 정렬한다. 보간하지 않는다.

    grid(studies.intervals.IntervalReport)를 주면 GSO 4.13 방식으로 정렬한다.
    - 슬롯 간격 = 추정한 측정 간격(가장 촘촘한 센서 기준)
    - 관측값은 가장 가까운 격자 시각 하나에만 배정하고, 허용 시각 차이 밖이면 제외한다.
    grid가 없으면 기존(1단계 CLI) 방식대로 freq 칸의 시작 시각으로 내림한다.
    """
    ensure_measured(frame, expected_source)
    sensors = list(dict.fromkeys(sensors))
    unknown = sorted(set(sensors) - set(frame["sensor"]))
    if unknown:
        raise ValueError(f"데이터에 없는 센서: {', '.join(unknown)} (있는 센서: {', '.join(sorted(set(frame['sensor'])))})")
    data = frame.loc[frame["sensor"].isin(sensors)].copy()
    if start is not None:
        data = data.loc[data["timestamp"] >= pd.Timestamp(start)]
    if end is not None:
        data = data.loc[data["timestamp"] <= pd.Timestamp(end)]
    if data.empty:
        raise ValueError("선택한 기간에 측정 행이 없습니다.")
    if "location" not in data.columns:
        data["location"] = ""

    locations = {}
    for sensor, group in data.groupby("sensor"):
        found = [value for value in group["location"].astype(str).unique() if value]
        if len(found) > 1:
            spans = []
            for value in found:
                stamps = group.loc[group["location"] == value, "timestamp"]
                spans.append(f"'{value}' {stamps.min():%Y-%m-%d %H:%M}~{stamps.max():%Y-%m-%d %H:%M}")
            raise ValueError(
                f"{sensor}의 설치 위치가 기간 중 바뀌었습니다({'; '.join(spans)}). "
                "위치가 다른 기간을 섞지 않도록 --start/--end로 기간을 나눠 분석해 주세요."
            )
        locations[sensor] = found[0] if found else ""

    alignment = None
    if grid is not None:
        from studies.intervals import assign_to_grid

        freq = grid.freq
        data, alignment = assign_to_grid(data, grid)
        off_grid = 0
        data = data.loc[data["slot"].notna()]
        if data.empty:
            raise ValueError(f"모든 관측 시각이 {grid.label} 격자의 허용 시각 차이 밖입니다. 고급 설정에서 허용 시각 차이를 확인해 주세요.")
    else:
        data["slot"] = data["timestamp"].dt.floor(freq)
        off_grid = int((data["slot"] != data["timestamp"]).sum())
    grouped = data.groupby(["slot", "sensor"])
    sizes = grouped.size()
    duplicate_rows = (sizes - 1).groupby(level="sensor").sum()
    spread = grouped[list(VARIABLES)].nunique()
    conflicts = (spread > 1).any(axis=1).groupby(level="sensor").sum()
    means = grouped[list(VARIABLES)].mean()

    slots = pd.date_range(data["slot"].min(), data["slot"].max(), freq=freq)
    present = sizes.unstack("sensor").reindex(index=slots, columns=sensors).notna()
    values = {}
    for variable in VARIABLES:
        values[variable] = means[variable].unstack("sensor").reindex(index=slots, columns=sensors)

    rows = []
    for sensor in sensors:
        row = {
            "센서": sensor,
            "위치": locations.get(sensor, ""),
            "기대_슬롯수": len(slots),
            "행_있는_슬롯수": int(present[sensor].sum()),
            "행_없는_슬롯수": int((~present[sensor]).sum()),
        }
        for variable, meta in VARIABLES.items():
            available = int(values[variable][sensor].notna().sum())
            row[f"{meta['label']}_값있음"] = available
            row[f"{meta['label']}_결측"] = len(slots) - available
        row["중복행수"] = int(duplicate_rows.get(sensor, 0))
        row["값충돌_중복수"] = int(conflicts.get(sensor, 0))
        rows.append(row)

    notes = []
    if off_grid:
        notes.append(f"{freq} 격자에 맞지 않는 시각 {off_grid}행을 해당 슬롯 시작 시각으로 내림 처리했습니다.")
    if alignment:
        if alignment["shifted_rows"]:
            notes.append(f"격자 시각과 조금 어긋난 관측 {alignment['shifted_rows']}행은 가장 가까운 격자 시각 하나에 배정했습니다(최대 {alignment['max_shift_seconds']:.0f}초 차이). 한 관측값은 한 칸에만 쓰입니다.")
        if alignment["outside_rows"]:
            detail = ", ".join(f"{key} {value}행" for key, value in alignment["outside_by_sensor"].items())
            notes.append(f"허용 시각 차이를 넘는 관측 {alignment['outside_rows']}행은 분석에서 제외했습니다({detail}).")
    if int(duplicate_rows.sum()):
        notes.append(f"같은 센서·슬롯의 중복 {int(duplicate_rows.sum())}행은 평균으로 합쳤습니다(값 충돌 {int(conflicts.sum())}건).")
    aligned = AlignedData(slots=slots, values=values, sensors=sensors, locations=locations, freq=freq, missing=pd.DataFrame(rows), notes=notes)
    aligned.alignment = alignment or {"outside_rows": 0, "outside_by_sensor": {}, "shifted_rows": 0, "max_shift_seconds": 0.0}
    aligned.duplicate_rows = int(duplicate_rows.sum())
    return aligned


def deviation_series(aligned, variable, center, others):
    """슬롯별 중앙 센서 편차. 모든 센서 값이 있는 슬롯만 분석에 포함한다."""
    if variable not in VARIABLES:
        raise ValueError(f"지원하지 않는 변수: {variable}")
    if center in others:
        raise ValueError("중앙 센서는 비교 센서 목록에 들어갈 수 없습니다.")
    if not others:
        raise ValueError("비교할 센서가 1개 이상 필요합니다.")
    group = [center, *others]
    wide = aligned.values[variable][group]
    complete = wide.notna().all(axis=1)
    mean_all = wide.mean(axis=1).where(complete)
    mean_others = wide[others].mean(axis=1).where(complete)
    center_values = wide[center].where(complete)
    series = pd.DataFrame(index=aligned.slots)
    series["date"] = aligned.slots.date
    series["hour"] = aligned.slots.hour
    for sensor in group:
        series[sensor] = wide[sensor]
    series["mean_all"] = mean_all
    series["mean_others"] = mean_others
    series["diff_center_all"] = center_values - mean_all
    series["diff_center_others"] = center_values - mean_others
    series["complete"] = complete
    return series


def _summary(diff):
    diff = diff.dropna()
    if diff.empty:
        return {"rmse": np.nan, "mae": np.nan, "bias": np.nan, "max_abs": np.nan}
    metrics = _metrics(diff.to_numpy(), np.zeros(len(diff)))
    return {"rmse": metrics["rmse"], "mae": metrics["mae"], "bias": float(diff.mean()), "max_abs": float(diff.abs().max())}


def hourly_metrics(series, variable, others_label, center):
    """시간대(0~23시)별 RMSE·MAE·평균편차와 관측 개수. 마지막 행은 전체 기간."""
    unit = VARIABLES[variable]["unit"]
    rows = []
    groups = [(hour, series.loc[series["hour"] == hour]) for hour in range(24)]
    groups.append(("전체", series))
    for hour, group in groups:
        used = group.loc[group["complete"]]
        all_stats = _summary(used["diff_center_all"])
        other_stats = _summary(used["diff_center_others"])
        rows.append({
            "시간대": hour,
            "기대_슬롯수": len(group),
            "관측수_n": len(used),
            "제외_슬롯수": len(group) - len(used),
            "관측일수": int(used["date"].nunique()),
            f"RMSE_중앙vs3점평균({unit})": all_stats["rmse"],
            f"MAE_중앙vs3점평균({unit})": all_stats["mae"],
            f"평균편차_중앙-3점평균({unit})": all_stats["bias"],
            f"RMSE_중앙vs{others_label}({unit})": other_stats["rmse"],
            f"MAE_중앙vs{others_label}({unit})": other_stats["mae"],
            f"평균편차_중앙-{others_label}({unit})": other_stats["bias"],
            f"최대절대편차_중앙-{others_label}({unit})": other_stats["max_abs"],
            f"평균_중앙({unit})": float(used[center].mean()) if len(used) else np.nan,
            f"평균_3점({unit})": float(used["mean_all"].mean()) if len(used) else np.nan,
        })
    return pd.DataFrame(rows)


def pairwise_hourly(aligned, variable, sensors):
    """센서 쌍(A−B)의 시간대별 차이. 양끝 센서 비교에 쓴다. 해당 두 센서 값이 모두 있는 슬롯만 사용."""
    unit = VARIABLES[variable]["unit"]
    wide = aligned.values[variable]
    rows = []
    for first, second in combinations(sensors, 2):
        diff = (wide[first] - wide[second]).rename("diff").to_frame()
        diff["hour"] = aligned.slots.hour
        groups = [(hour, diff.loc[diff["hour"] == hour, "diff"]) for hour in range(24)]
        groups.append(("전체", diff["diff"]))
        for hour, values in groups:
            stats = _summary(values)
            rows.append({
                "변수": VARIABLES[variable]["label"],
                "단위": unit,
                "센서쌍": f"{first}-{second}",
                "A_위치": aligned.locations.get(first, ""),
                "B_위치": aligned.locations.get(second, ""),
                "시간대": hour,
                "관측수_n": int(values.notna().sum()),
                "평균차이_A-B": stats["bias"],
                "RMSE_A-B": stats["rmse"],
                "MAE_A-B": stats["mae"],
                "최대절대차이": stats["max_abs"],
            })
    return pd.DataFrame(rows)


def analyze(frame, *, center, others=None, freq=DEFAULT_FREQ, start=None, end=None, expected_source=MEASURED):
    """실측 long 형식 DataFrame(timestamp, sensor, location, temperature, humidity, source)을 분석한다."""
    ensure_measured(frame, expected_source)
    sensors_in_data = sorted(set(frame["sensor"]))
    if center not in sensors_in_data:
        raise ValueError(f"중앙 센서 '{center}'가 데이터에 없습니다. 있는 센서: {', '.join(sensors_in_data)}")
    others = [sensor for sensor in (others or sensors_in_data) if sensor != center]
    if len(others) < 2:
        raise ValueError("중앙 센서 외에 비교 센서가 2개 이상 필요합니다.")
    aligned = align_sensors(frame, [center, *others], freq=freq, start=start, end=end, expected_source=expected_source)
    others_label = f"나머지{len(others)}점평균"
    ratio_expected = len(others) / (len(others) + 1)
    result = {"aligned": aligned, "center": center, "others": others, "others_label": others_label, "variables": {}}
    for variable in VARIABLES:
        series = deviation_series(aligned, variable, center, others)
        hourly = hourly_metrics(series, variable, others_label, center)
        used = series.loc[series["complete"]]
        check = used["diff_center_all"] - ratio_expected * used["diff_center_others"]
        result["variables"][variable] = {
            "series": series,
            "hourly": hourly,
            "pairwise": pairwise_hourly(aligned, variable, [center, *others]),
            "identity_ratio": ratio_expected,
            "identity_max_error": float(check.abs().max()) if len(check) else np.nan,
            "complete_slots": int(series["complete"].sum()),
            "excluded_slots": int((~series["complete"]).sum()),
        }
    return result


def timeseries_table(result, variable):
    """PPT 시계열 그래프용 슬롯별 표."""
    unit = VARIABLES[variable]["unit"]
    series = result["variables"][variable]["series"]
    label = result["others_label"]
    table = pd.DataFrame({
        "시각": series.index.strftime("%Y-%m-%d %H:%M"),
        "날짜": series["date"].astype(str).to_numpy(),
        "시간대": series["hour"].to_numpy(),
    })
    for sensor in [result["center"], *result["others"]]:
        table[f"{sensor}({unit})"] = series[sensor].to_numpy()
    table[f"3점평균({unit})"] = series["mean_all"].to_numpy()
    table[f"{label}({unit})"] = series["mean_others"].to_numpy()
    table[f"편차_중앙-3점평균({unit})"] = series["diff_center_all"].to_numpy()
    table[f"편차_중앙-{label}({unit})"] = series["diff_center_others"].to_numpy()
    table["분석포함"] = np.where(series["complete"].to_numpy(), "포함", "제외(결측)")
    return table
