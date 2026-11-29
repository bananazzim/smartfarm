"""프로젝트 CSV 원문 → 분석용 DataFrame, 센서 위치 구간, 분석 기간.

- 원문은 measurements.field_csv 리더로 읽는다(현장 형식, 한국어 측정일시 형식, 영문 열 모두).
- 물리적으로 불가능한 값(온도 -50~80°C, 습도 0~100% 밖)은 NaN으로 두고 개수를 보고한다. 보간하지 않는다.
- 센서의 위치(위치 문자열 또는 X·Y·Z 좌표)가 기록 중간에 바뀌면 새 위치 구간으로 나눈다.
  모든 센서의 위치가 그대로인 시간 범위를 "분석 기간"으로 정의하고, 분석은 한 기간 안에서만 한다.
"""
import hashlib
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from measurements.field_csv import COORDINATE_COLUMNS, _decode, read_field_text

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_ROWS = 200_000
VALUE_RANGES = {"temperature": (-50.0, 80.0), "humidity": (0.0, 100.0)}
COLUMN_LABELS = {
    "timestamp": "측정일시",
    "date": "날짜",
    "time": "시간",
    "greenhouse_id": "온실ID",
    "sensor": "센서ID",
    "location": "위치 설명",
    "temperature": "온도(°C)",
    "humidity": "습도(%)",
    "x": "X좌표(m)",
    "y": "Y좌표(m)",
    "z": "Z좌표(m)",
}


def natural_key(text):
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", str(text))]


def sort_sensors(labels):
    return sorted(labels, key=natural_key)


@dataclass
class Segment:
    sensor: str
    index: int
    start: pd.Timestamp
    end: pd.Timestamp
    rows: int
    location: str
    x: float | None
    y: float | None
    z: float | None

    @property
    def csv_coordinates(self):
        return [self.x, self.y, self.z]

    @property
    def has_coordinates(self):
        return all(value is not None for value in self.csv_coordinates)


@dataclass
class Period:
    index: int
    start: pd.Timestamp
    end: pd.Timestamp  # 마지막 측정 시각(포함)
    next_start: pd.Timestamp | None  # 다음 기간 시작(제외 경계)
    segments: dict = field(default_factory=dict)  # sensor -> Segment
    rows: int = 0

    @property
    def label(self):
        return f"{self.start:%Y-%m-%d %H:%M} ~ {self.end:%Y-%m-%d %H:%M}"


@dataclass
class Dataset:
    frame: pd.DataFrame
    report: object
    sensors: list
    segments: dict  # sensor -> [Segment]
    periods: list
    out_of_range: dict

    def period(self, index):
        if not self.periods:
            raise ValueError("분석 가능한 기간이 없습니다.")
        return self.periods[index] if 0 <= index < len(self.periods) else self.periods[0]

    def period_frame(self, period):
        frame = self.frame.loc[self.frame["timestamp"] >= period.start]
        if period.next_start is not None:
            frame = frame.loc[frame["timestamp"] < period.next_start]
        return frame


def _clean_float(value):
    if value is None:
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def parse_text(text, *, filename="upload.csv", sha256="", encoding="utf-8", data_kind="measured"):
    frame, report = read_field_text(text, path=filename, sha256=sha256, encoding=encoding)
    if len(frame) > MAX_ROWS:
        raise ValueError(f"측정 행이 {len(frame):,}개입니다. 한 번에 {MAX_ROWS:,}행까지 분석할 수 있습니다. 기간을 나눠 업로드해 주세요.")
    frame["source"] = data_kind
    out_of_range = {}
    for key, (low, high) in VALUE_RANGES.items():
        bad = frame[key].notna() & ~frame[key].between(low, high)
        out_of_range[key] = int(bad.sum())
        frame.loc[bad, key] = np.nan
    for axis in COORDINATE_COLUMNS:
        if axis not in frame.columns:
            frame[axis] = np.nan
    if "location" not in frame.columns:
        frame["location"] = ""
    frame["location"] = frame["location"].fillna("").astype(str)
    frame = frame.sort_values(["timestamp", "sensor", "line_no"], kind="stable").reset_index(drop=True)
    sensors = sort_sensors(frame["sensor"].unique())
    segments = position_segments(frame, sensors)
    periods = analysis_periods(frame, segments)
    return Dataset(frame=frame, report=report, sensors=sensors, segments=segments, periods=periods, out_of_range=out_of_range)


def position_segments(frame, sensors):
    """센서별 위치 구간. 비어 있는 좌표·위치는 직전(없으면 직후) 값을 이어받아 위치 변경으로 보지 않는다."""
    result = {}
    for sensor in sensors:
        group = frame.loc[frame["sensor"] == sensor, ["timestamp", "location", *COORDINATE_COLUMNS]].copy()
        group["location"] = group["location"].replace("", np.nan)
        filled = group[["location", *COORDINATE_COLUMNS]].ffill().bfill()
        keys = filled["location"].fillna("").astype(str)
        for axis in COORDINATE_COLUMNS:
            keys = keys + "|" + filled[axis].map(lambda v: "" if pd.isna(v) else f"{float(v):.4f}")
        segment_ids = (keys != keys.shift()).cumsum() - 1
        segments = []
        for index, part in group.groupby(segment_ids.to_numpy(), sort=True):
            first = filled.loc[part.index[0]]
            segments.append(Segment(
                sensor=sensor,
                index=int(index),
                start=part["timestamp"].min(),
                end=part["timestamp"].max(),
                rows=len(part),
                location="" if pd.isna(first["location"]) else str(first["location"]),
                **{axis: _clean_float(first[axis]) if not pd.isna(first[axis]) else None for axis in COORDINATE_COLUMNS},
            ))
        result[sensor] = segments
    return result


def analysis_periods(frame, segments):
    """모든 센서의 위치가 그대로인 연속 구간. 위치 변경 시각마다 새 기간이 시작한다."""
    if frame.empty:
        return []
    changes = sorted({segment.start for items in segments.values() for segment in items[1:]})
    starts = [frame["timestamp"].min(), *[stamp for stamp in changes if stamp > frame["timestamp"].min()]]
    periods = []
    for index, start in enumerate(starts):
        next_start = starts[index + 1] if index + 1 < len(starts) else None
        mask = frame["timestamp"] >= start
        if next_start is not None:
            mask &= frame["timestamp"] < next_start
        part = frame.loc[mask]
        if part.empty:
            continue
        active = {}
        for sensor, items in segments.items():
            chosen = [segment for segment in items if segment.start <= start] or items[:1]
            active[sensor] = chosen[-1]
        periods.append(Period(index=len(periods), start=part["timestamp"].min(), end=part["timestamp"].max(), next_start=next_start, segments=active, rows=len(part)))
    return periods


def read_upload(upload):
    """업로드 파일 → (원문, 인코딩, SHA-256). 크기·확장자·인코딩만 확인한다."""
    name = Path(upload.name or "upload.csv").name
    if Path(name).suffix.lower() in {".xlsx", ".xls"}:
        raise ValueError("엑셀 파일(xlsx)은 바로 읽을 수 없습니다. Excel에서 '다른 이름으로 저장 → CSV UTF-8'로 저장한 뒤 올려 주세요.")
    if upload.size > MAX_UPLOAD_BYTES:
        raise ValueError("CSV 파일은 5MB 이하로 올려 주세요. 기간을 나눠 여러 프로젝트로 분석할 수 있습니다.")
    content = upload.read()
    if not content.strip():
        raise ValueError("빈 파일입니다.")
    text, encoding = _decode(content)
    return name, text, encoding, hashlib.sha256(content).hexdigest()


def build_summary(dataset, filename):
    """업로드 직후 보여 줄 요약. JSON으로 저장한다."""
    frame, report = dataset.frame, dataset.report
    warnings = []
    if report.bad_timestamp_rows:
        warnings.append(f"시각을 해석할 수 없는 {report.bad_timestamp_rows}행은 제외했습니다.")
    for key, label in (("temperature", "온도"), ("humidity", "습도")):
        if report.blank_values[key]:
            warnings.append(f"{label} 빈 값 {report.blank_values[key]}개는 결측으로 둡니다(보간하지 않음).")
        if report.non_numeric_values[key]:
            warnings.append(f"{label}에 숫자가 아닌 값 {report.non_numeric_values[key]}개가 있어 결측으로 둡니다.")
        if dataset.out_of_range[key]:
            low, high = VALUE_RANGES[key]
            warnings.append(f"{label} 값 중 {dataset.out_of_range[key]}개가 허용 범위({low:g}~{high:g}) 밖이라 결측으로 둡니다.")
    if len(dataset.periods) > 1:
        warnings.append(f"기록 중에 센서 위치가 바뀌어 {len(dataset.periods)}개 기간으로 나눴습니다. 4단계에서 분석할 기간을 고릅니다.")
    duplicates = int(frame.duplicated(["sensor", "timestamp"]).sum())
    if duplicates:
        warnings.append(f"같은 센서·같은 시각의 중복 {duplicates}행이 있습니다. 같은 측정 칸의 값은 평균으로 합치고 충돌 건수를 결과에 표시합니다.")
    from .intervals import detect_intervals

    interval = detect_intervals(frame, dataset.sensors)
    warnings.extend(interval.notes)
    has_coordinates = bool(frame[list(COORDINATE_COLUMNS)].notna().all(axis=1).any())
    if not has_coordinates:
        warnings.append("CSV에 센서 좌표(X·Y·Z)가 없습니다. 4단계에서 설치 좌표를 직접 입력할 수 있습니다.")
    per_sensor = []
    for sensor in dataset.sensors:
        rows = frame.loc[frame["sensor"] == sensor]
        per_sensor.append({
            "sensor": sensor,
            "rows": int(len(rows)),
            "valid_temperature": int(rows["temperature"].notna().sum()),
            "valid_humidity": int(rows["humidity"].notna().sum()),
            "location": dataset.segments[sensor][0].location,
            "segments": len(dataset.segments[sensor]),
        })
    valid_sensors = [item["sensor"] for item in per_sensor if item["valid_temperature"] or item["valid_humidity"]]
    greenhouse_ids = sorted({value for value in frame.get("greenhouse_id", pd.Series(dtype=str)).astype(str).str.strip() if value and value.lower() not in {"null", "nan", "none"}})
    columns = [{"key": key, "header": header, "label": COLUMN_LABELS.get(key, key)} for key, header in report.columns.items()]
    return {
        "filename": filename,
        "rows": int(len(frame)),
        "sensors": dataset.sensors,
        "valid_sensor_count": len(valid_sensors),
        "per_sensor": per_sensor,
        "start": f"{frame['timestamp'].min():%Y-%m-%d %H:%M}",
        "end": f"{frame['timestamp'].max():%Y-%m-%d %H:%M}",
        "days": int(frame["timestamp"].dt.normalize().nunique()),
        "columns": columns,
        "has_coordinates": has_coordinates,
        "has_location_text": bool(frame["location"].astype(str).str.strip().ne("").any()),
        "greenhouse_ids": greenhouse_ids,
        "periods": len(dataset.periods),
        "skipped_lines": len(report.skipped_lines),
        "warnings": warnings,
        "max_coordinates": {axis: _clean_float(frame[axis].max()) for axis in COORDINATE_COLUMNS},
        "interval": interval.as_dict(),
    }


def validate_for_analysis(dataset):
    """업로드 단계에서 막아야 하는 문제. 사용자가 고칠 수 있도록 구체적으로 안내한다."""
    problems = []
    usable = [sensor for sensor in dataset.sensors if dataset.frame.loc[dataset.frame["sensor"] == sensor, ["temperature", "humidity"]].notna().any().any()]
    if len(usable) < 3:
        problems.append(f"온도·습도 값이 있는 센서가 {len(usable)}개입니다({', '.join(usable) or '없음'}). 중앙 센서 1개와 비교 센서 2개 이상, 총 3개 이상이 필요합니다. 센서ID 열에 센서 이름이 들어 있는지 확인해 주세요.")
    if dataset.frame[["temperature", "humidity"]].isna().all().all():
        problems.append("온도와 습도 값이 모두 비어 있거나 숫자가 아닙니다.")
    return problems


def suggest_name(filename, summary):
    stem = Path(filename).stem
    stem = re.sub(r"[_]+", " ", stem).strip() or "분석"
    try:
        start = pd.Timestamp(summary["start"])
        end = pd.Timestamp(summary["end"])
        span = f"{start:%m/%d}" if start.normalize() == end.normalize() else f"{start:%m/%d}~{end:%m/%d}"
        return f"{stem} · {span}"[:120]
    except (KeyError, ValueError):
        return stem[:120]
