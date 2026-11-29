"""현장 기록 형식(주차 제목행 + 날짜/시간 분리) 온습도 CSV 리더.

DB를 거치지 않고 실측 파일을 그대로 분석 엔진에 넘기기 위한 모듈이다.
샘플(DEMO) 데이터를 만들거나 섞지 않으며, 결측값을 보간하지 않는다.

지원 형식 예::

    1주차
    날짜,시간,센서,위치,온도(°C),습도(%)
    2026-11-17,17:00,센서1,배지 높이 / 온실 끝,15.0,67.0

- 헤더 앞의 제목행(예: "1주차")과 파일 중간에 반복되는 제목행·헤더행은 건너뛴다.
- "측정일시" 한 열 형식도 허용한다.
- 숫자가 아니거나 비어 있는 온도·습도는 NaN으로 두고 개수를 집계한다.
"""
import csv
import hashlib
import io
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

DATA_KIND = "measured"
DATA_KIND_LABEL = "실측 CSV"

COLUMN_ALIASES = {
    "날짜": "date",
    "일자": "date",
    "date": "date",
    "시간": "time",
    "시각": "time",
    "time": "time",
    "측정일시": "timestamp",
    "timestamp": "timestamp",
    "센서": "sensor",
    "센서id": "sensor",
    "센서ID": "sensor",
    "sensor": "sensor",
    "sensor_id": "sensor",
    "위치": "location",
    "location": "location",
    "온도(°c)": "temperature",
    "온도(°C)": "temperature",
    "온도": "temperature",
    "temperature": "temperature",
    "습도(%)": "humidity",
    "상대습도(%)": "humidity",
    "습도": "humidity",
    "humidity": "humidity",
    # 좌표·온실 식별 열(선택). 없으면 NaN/빈 값으로 둔다.
    "x좌표(m)": "x",
    "x좌표": "x",
    "x(m)": "x",
    "x": "x",
    "y좌표(m)": "y",
    "y좌표": "y",
    "y(m)": "y",
    "y": "y",
    "z좌표(m)": "z",
    "z좌표": "z",
    "z(m)": "z",
    "z": "z",
    "온실id": "greenhouse_id",
    "온실": "greenhouse_id",
    "greenhouse_id": "greenhouse_id",
}
VALUE_COLUMNS = ("temperature", "humidity")
COORDINATE_COLUMNS = ("x", "y", "z")
# 오프셋(Z, +09:00 등)이 붙은 ISO 시각. 오프셋이 있으면 분석 시간대로 변환한 뒤 벽시계 시각을 쓴다.
_OFFSET_PATTERN = r"\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?\s*(?:Z|z|[+-]\d{2}:?\d{2})$"
DEFAULT_TIME_ZONE = "Asia/Seoul"


@dataclass
class FieldReadReport:
    path: str
    sha256: str
    encoding: str
    data_rows: int = 0
    skipped_lines: list = field(default_factory=list)  # (line_no, reason, text)
    bad_timestamp_rows: int = 0
    blank_values: dict = field(default_factory=lambda: {key: 0 for key in VALUE_COLUMNS})
    non_numeric_values: dict = field(default_factory=lambda: {key: 0 for key in VALUE_COLUMNS})
    columns: dict = field(default_factory=dict)  # 인식한 의미 -> 원래 헤더 문자열 (첫 헤더 기준)


def _normalize_header(cell):
    text = str(cell).strip().lstrip("﻿")
    return COLUMN_ALIASES.get(text, COLUMN_ALIASES.get(text.lower()))


def _header_map(cells):
    mapping = {}
    for index, cell in enumerate(cells):
        name = _normalize_header(cell)
        if name and name not in mapping:
            mapping[name] = index
    has_time = "timestamp" in mapping or {"date", "time"} <= set(mapping)
    if has_time and "sensor" in mapping and set(VALUE_COLUMNS) <= set(mapping):
        return mapping
    return None


def _decode(content):
    for encoding in ("utf-8-sig", "cp949"):
        try:
            return content.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise ValueError("CSV 인코딩을 확인할 수 없습니다. UTF-8 또는 CP949로 저장해 주세요.")


BLANK_TOKENS = {"", "null", "nan", "none", "-"}


def _to_numbers(raw, key, report):
    """빈 값과 숫자가 아닌 값을 NaN으로 두고 각각의 개수를 보고서에 남긴다."""
    text = raw.astype(str).str.strip()
    blank = text.str.lower().isin(BLANK_TOKENS)
    numbers = pd.to_numeric(text.where(~blank), errors="coerce").astype(float)
    numbers = numbers.where(np.isfinite(numbers))
    report.blank_values[key] = int(blank.sum())
    report.non_numeric_values[key] = int((numbers.isna() & ~blank).sum())
    return numbers


def _stamp_text(row, mapping):
    if "timestamp" in mapping:
        return row[mapping["timestamp"]].strip()
    return f"{row[mapping['date']].strip()} {row[mapping['time']].strip()}".strip()


def _parse_naive(series):
    stamps = pd.to_datetime(series, errors="coerce", format="ISO8601")
    retry = stamps.isna() & series.str.strip().ne("")
    if retry.any():
        stamps.loc[retry] = pd.to_datetime(series[retry], errors="coerce", format="mixed")
    stamps = pd.to_datetime(stamps, errors="coerce")
    if getattr(stamps.dt, "tz", None) is not None:
        stamps = stamps.dt.tz_localize(None)
    return stamps.astype("datetime64[ns]")


def _parse_stamps(texts, time_zone=DEFAULT_TIME_ZONE):
    """측정 시각을 분석 시간대의 벽시계 시각(naive)으로 변환한다.

    - 오프셋이 없는 시각은 이미 현지 시각으로 본다.
    - 오프셋이 있는 시각(예: 2026-11-17T08:00:00Z)은 time_zone으로 변환한다. 변환하지 않으면
      UTC 벽시계 시각이 그대로 남아 시간대(0~23시) 집계가 9시간 밀린다.
    - ISO 형식을 먼저 일괄 변환하고, 실패한 값만 다른 표기(예: 2026/11/17)로 다시 시도한다.
    """
    series = pd.Series(texts, dtype="object").astype(str).str.strip()
    has_offset = series.str.contains(_OFFSET_PATTERN, regex=True)
    stamps = _parse_naive(series.where(~has_offset, ""))
    if has_offset.any():
        aware = pd.to_datetime(series[has_offset], errors="coerce", utc=True, format="ISO8601")
        local = aware.dt.tz_convert(time_zone).dt.tz_localize(None).astype("datetime64[ns]")
        stamps.loc[has_offset] = local
    return stamps


def read_field_text(text, *, path="<memory>", sha256="", encoding="utf-8", time_zone=DEFAULT_TIME_ZONE):
    """현장 형식 CSV 문자열을 long 형식 DataFrame과 읽기 보고서로 변환한다.

    좌표(x, y, z)와 온실ID 열이 있으면 함께 읽는다. 없으면 NaN·빈 문자열로 둔다.
    """
    report = FieldReadReport(path=path, sha256=sha256, encoding=encoding)
    mapping = None
    records = []
    for line_no, row in enumerate(csv.reader(io.StringIO(text)), start=1):
        if not row or all(not str(cell).strip() for cell in row):
            continue
        header = _header_map(row)
        if header:
            mapping = header
            if not report.columns:
                report.columns = {name: str(row[index]).strip().lstrip("﻿") for name, index in header.items()}
            report.skipped_lines.append((line_no, "header", ",".join(row)))
            continue
        if mapping is None or len(row) <= max(mapping.values()):
            report.skipped_lines.append((line_no, "title_or_short_row", ",".join(row)))
            continue
        sensor = row[mapping["sensor"]].strip()
        if not sensor:
            report.skipped_lines.append((line_no, "no_sensor", ",".join(row)))
            continue
        records.append({
            "timestamp": _stamp_text(row, mapping),
            "sensor": sensor,
            "location": row[mapping["location"]].strip() if "location" in mapping else "",
            "temperature": row[mapping["temperature"]],
            "humidity": row[mapping["humidity"]],
            **{axis: row[mapping[axis]] if axis in mapping else "" for axis in COORDINATE_COLUMNS},
            "greenhouse_id": row[mapping["greenhouse_id"]].strip() if "greenhouse_id" in mapping else "",
            "source": DATA_KIND,
            "source_file": Path(path).name,
            "line_no": line_no,
        })
    if mapping is None:
        raise ValueError("헤더(날짜·시간 또는 측정일시, 센서, 온도, 습도)를 찾지 못했습니다.")
    if not records:
        raise ValueError("측정 행이 없습니다.")
    frame = pd.DataFrame(records)
    raw_stamps = frame["timestamp"].copy()
    frame["timestamp"] = _parse_stamps(frame["timestamp"].tolist(), time_zone)
    bad = frame["timestamp"].isna()
    if bad.any():
        report.bad_timestamp_rows = int(bad.sum())
        for line_no, raw in zip(frame.loc[bad, "line_no"], raw_stamps[bad]):
            report.skipped_lines.append((int(line_no), "bad_timestamp", raw))
        frame = frame.loc[~bad].reset_index(drop=True)
    if frame.empty:
        raise ValueError("유효한 측정 시각이 있는 행이 없습니다.")
    report.data_rows = len(frame)
    for key in VALUE_COLUMNS:
        frame[key] = _to_numbers(frame[key], key, report)
    for axis in COORDINATE_COLUMNS:
        text = frame[axis].astype(str).str.strip()
        numbers = pd.to_numeric(text.where(~text.str.lower().isin(BLANK_TOKENS)), errors="coerce").astype(float)
        frame[axis] = numbers.where(np.isfinite(numbers))
    return frame, report


def read_field_file(path):
    """실측 CSV 파일 하나를 읽는다. xlsx는 CSV로 저장한 뒤 사용한다."""
    path = Path(path)
    if path.suffix.lower() in {".xlsx", ".xls"}:
        raise ValueError(f"{path.name}: xlsx는 지원하지 않습니다. Excel에서 'CSV UTF-8'로 저장한 뒤 사용해 주세요.")
    content = path.read_bytes()
    text, encoding = _decode(content)
    return read_field_text(text, path=str(path), sha256=hashlib.sha256(content).hexdigest(), encoding=encoding)


def read_field_files(paths):
    frames, reports = [], []
    for path in paths:
        frame, report = read_field_file(path)
        frames.append(frame)
        reports.append(report)
    return pd.concat(frames, ignore_index=True), reports
