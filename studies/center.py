"""중앙 센서 자동 추천 (GSO 4.12).

온실 평면의 기하 중심 (L/2, W/2)에서 각 센서의 수평 거리를 재어 가장 가까운 센서를 "후보"로 추천한다.
- 높이(Z)는 거리 계산에 쓰지 않는다. 설치 높이는 별도 측정 조건으로 화면에 보인다.
- 분석에 포함한 센서 모두에 유효한 X·Y 좌표가 있을 때만 추천한다. 하나라도 없으면 수동 선택.
- 가장 가까운 거리가 TIE_TOLERANCE_M 이내로 같은 센서가 둘 이상이면 동률로 보고 추천하지 않는다(사용자가 고른다).
- CSV 위치 설명에 '중앙'이 들어간 센서가 좌표 추천과 다르면 충돌로 표시한다.
추천은 확정이 아니다. views에서 사용자가 "네/아니요"로 확인해야 저장된다.
"""
import math

TIE_TOLERANCE_M = 0.001  # 1 mm 이내 거리 차이는 같은 거리로 본다(좌표 입력 단위가 0.001 m).


def geometric_center(length, width):
    return float(length) / 2, float(width) / 2


def location_center(rows):
    """위치 설명에 '중앙'이 들어간 센서(정확히 하나일 때만)."""
    found = sorted({row["label"] for row in rows if "중앙" in str(row.get("location") or "")})
    return found[0] if len(found) == 1 else None


def recommend_center(rows, length, width):
    """rows: [{label, x, y, included, rows(optional)}]. 반환 dict.

    status: "ok"(추천 있음) | "tie"(동률) | "unavailable"(좌표 부족·치수 없음)
    """
    text_center = location_center(rows)
    base = {"status": "unavailable", "sensor": None, "tied": [], "distances": [], "reason": "", "location_center": text_center, "conflict": False}
    if length is None or width is None:
        return {**base, "reason": "온실 길이·폭이 없어 기하 중심을 계산할 수 없습니다."}
    candidates = [row for row in rows if row.get("included", True) and row.get("rows", 1)]
    if not candidates:
        return {**base, "reason": "분석에 포함한 센서가 없습니다."}
    missing = [row["label"] for row in candidates if not _valid(row.get("x")) or not _valid(row.get("y"))]
    if missing:
        return {**base, "reason": f"좌표가 없는 센서가 있어({', '.join(missing)}) 자동 추천을 하지 않습니다. 중앙 센서를 직접 선택해 주세요."}
    cx, cy = geometric_center(length, width)
    distances = sorted(
        ({"label": row["label"], "distance": round(math.hypot(float(row["x"]) - cx, float(row["y"]) - cy), 4)} for row in candidates),
        key=lambda item: item["distance"],
    )
    best = distances[0]["distance"]
    tied = [item["label"] for item in distances if item["distance"] - best <= TIE_TOLERANCE_M]
    result = {**base, "distances": distances, "center_xy": (round(cx, 4), round(cy, 4))}
    if len(tied) > 1:
        return {**result, "status": "tie", "tied": tied, "reason": f"{', '.join(tied)}이(가) 온실 중심에서 같은 거리({best:.3f} m)입니다. 실제 중앙 센서를 직접 선택해 주세요."}
    sensor = tied[0]
    return {**result, "status": "ok", "sensor": sensor, "distance": best, "conflict": bool(text_center and text_center != sensor)}


def _valid(value):
    if value is None:
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False
