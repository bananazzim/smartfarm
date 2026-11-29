"""단계형 분석 흐름: 1 CSV 업로드 → 2 이름 → 3 온실 크기 → 4 센서 위치 → 5 중앙 센서 분석."""
import logging
import math
from types import SimpleNamespace
from urllib.parse import quote

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from greenhouses.models import Greenhouse
from sensors.geometry import validate_position

from . import analysis as engine
from .center import recommend_center
from .dataset import build_summary, parse_text, read_upload, suggest_name, validate_for_analysis
from .demo import DEMO_DIMENSIONS, DEMO_FILENAME, demo_csv_text
from .forms import GreenhouseForm, NameForm, SettingsForm
from .intervals import detect_intervals
from .models import AnalysisProject, ProjectSensor

logger = logging.getLogger(__name__)

STEPS = (
    (1, "CSV 업로드", "studies:home"),
    (2, "분석 이름", "studies:name"),
    (3, "온실 크기", "studies:greenhouse"),
    (4, "센서 위치", "studies:sensors"),
    (5, "일치도 분석", "studies:analysis"),
)


def _steps(project, current):
    done = project.completed_step if project else 0
    items = []
    for number, label, name in STEPS:
        reachable = number == 1 or (project is not None and number <= done + 1)
        url = reverse(name) if number == 1 else (reverse(name, args=[project.pk]) if reachable else "")
        items.append({"number": number, "label": label, "url": url, "current": number == current, "done": number <= done and number != current, "locked": not reachable})
    return items


def _dataset(project):
    return parse_text(project.source_text, filename=project.source_filename, sha256=project.source_sha256, encoding=project.source_encoding, data_kind=project.data_kind)


def _require(project, step):
    """앞 단계를 끝내지 않았으면 그 단계로 보낸다."""
    needed = project.completed_step + 1
    if step > needed:
        number, label, name = STEPS[needed - 1]
        return redirect(name, project.pk) if number > 1 else redirect(name)
    return None


def _context(project, current, **extra):
    return {"project": project, "steps": _steps(project, current), "current_step": current, "is_demo": project.is_demo if project else None, **extra}


def _house(project):
    return SimpleNamespace(length_m=project.length_m, width_m=project.width_m, height_m=project.height_m, shape=project.shape)


def _create_project(*, filename, text, encoding, sha256, data_kind, name=""):
    dataset = parse_text(text, filename=filename, sha256=sha256, encoding=encoding, data_kind=data_kind)
    problems = validate_for_analysis(dataset)
    if problems:
        raise ValueError(" ".join(problems))
    summary = build_summary(dataset, filename)
    summary["suggested_name"] = suggest_name(filename, summary)
    centers = sorted({sensor for sensor, items in dataset.segments.items() if any("중앙" in item.location for item in items)})
    project = AnalysisProject.objects.create(
        name=name, data_kind=data_kind, source_filename=filename, source_sha256=sha256, source_encoding=encoding,
        source_text=text, summary=summary, center_label=centers[0] if len(centers) == 1 else "",
    )
    ProjectSensor.objects.bulk_create([
        ProjectSensor(project=project, label=sensor, segment=segment.index, x=segment.x, y=segment.y, z=segment.z)
        for sensor, items in dataset.segments.items() for segment in items
    ])
    return project


def home(request, errors=None, status=200):
    recent = AnalysisProject.objects.only("id", "name", "data_kind", "source_filename", "updated_at", "summary", "center_label", "sensors_confirmed", "length_m", "width_m", "height_m", "shape")[:6]
    return render(request, "studies/upload.html", {**_context(None, 1), "recent": recent, "errors": errors or []}, status=status)


@require_POST
def upload(request):
    upload_file = request.FILES.get("file")
    if not upload_file:
        return home(request, errors=["CSV 파일을 선택하거나 이 영역에 끌어다 놓아 주세요."], status=400)
    try:
        filename, text, encoding, sha256 = read_upload(upload_file)
        project = _create_project(filename=filename, text=text, encoding=encoding, sha256=sha256, data_kind=AnalysisProject.Kind.MEASURED)
    except ValueError as exc:
        return home(request, errors=[str(exc)], status=400)
    return redirect("studies:name", project.pk)


@require_POST
def demo(request):
    import hashlib

    text = demo_csv_text()
    project = _create_project(filename=DEMO_FILENAME, text=text, encoding="utf-8", sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(), data_kind=AnalysisProject.Kind.DEMO)
    for key, value in DEMO_DIMENSIONS.items():
        setattr(project, key, value)
    project.summary["suggested_name"] = "DEMO · 예시 단동온실 3일"
    project.save()
    messages.info(request, "DEMO 예시 데이터로 프로젝트를 만들었습니다. 실측 결과가 아닙니다.")
    return redirect("studies:name", project.pk)


def project_list(request):
    return render(request, "studies/list.html", {**_context(None, 0), "projects": AnalysisProject.objects.all()})


@require_http_methods(["GET", "POST"])
def name_step(request, pk):
    project = get_object_or_404(AnalysisProject, pk=pk)
    initial = None if project.name else {"name": project.summary.get("suggested_name", "")}
    form = NameForm(request.POST or None, instance=project, initial=initial)
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect("studies:greenhouse", project.pk)
    dataset = _dataset(project)
    interval = detect_intervals(dataset.frame, dataset.sensors).as_dict()
    return render(request, "studies/name.html", _context(project, 2, form=form, summary=project.summary, interval=interval))


@require_http_methods(["GET", "POST"])
def greenhouse_step(request, pk):
    project = get_object_or_404(AnalysisProject, pk=pk)
    if response := _require(project, 3):
        return response
    form = GreenhouseForm(request.POST or None, instance=project, initial=None if project.shape else {"shape": Greenhouse.Shape.SINGLE})
    if request.method == "POST" and form.is_valid():
        project = form.save()
        if project.sensors_confirmed and _invalid_positions(project):
            project.sensors_confirmed = False
            project.save(update_fields=["sensors_confirmed", "updated_at"])
            messages.warning(request, "바뀐 온실 크기를 벗어나는 센서 좌표가 있어 센서 위치를 다시 확인해야 합니다.")
        return redirect("studies:sensors", project.pk)
    ids = project.summary.get("greenhouse_ids", [])
    matches = [g for g in Greenhouse.objects.filter(pk__in=[int(i) for i in ids if str(i).isdigit()])]
    return render(request, "studies/greenhouse.html", _context(project, 3, form=form, summary=project.summary, matches=matches))


def _invalid_positions(project):
    house = _house(project)
    for sensor in project.sensors.all():
        coordinates = [sensor.x, sensor.y, sensor.z]
        if all(value is not None for value in coordinates):
            try:
                validate_position(house, coordinates)
            except ValueError:
                return True
    return False


def _sensor_rows(project, dataset, period):
    stored = {(item.label, item.segment): item for item in project.sensors.all()}
    rows = []
    counts = dataset.period_frame(period).groupby("sensor").size()
    for index, sensor in enumerate(dataset.sensors):
        segment = period.segments[sensor]
        record = stored.get((sensor, segment.index))
        if record is None:
            record = ProjectSensor.objects.create(project=project, label=sensor, segment=segment.index, x=segment.x, y=segment.y, z=segment.z)
        rows.append({
            "index": index,
            "label": sensor,
            "segment": segment.index,
            "segments_total": len(dataset.segments[sensor]),
            "location": segment.location,
            "csv": segment.csv_coordinates,
            "has_csv": segment.has_coordinates,
            "x": record.x, "y": record.y, "z": record.z,
            "included": record.included,
            "rows": int(counts.get(sensor, 0)),
            "record": record,
            "error": "",
        })
    return rows


def _parse_coordinate(raw):
    raw = (raw or "").strip().replace(",", ".")
    if not raw:
        return None
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError
    return value


def _geometry_notes(project, rows, center):
    notes = {}
    if not project.has_dimensions:
        return notes
    length, width = float(project.length_m), float(project.width_m)
    placed = [row for row in rows if None not in (row["x"], row["y"], row["z"]) and row["included"]]
    if placed:
        heights = [row["z"] for row in placed]
        notes["height_min"], notes["height_max"] = min(heights), max(heights)
        notes["height_range"] = round(max(heights) - min(heights), 3)
    target = next((row for row in rows if row["label"] == center), None)
    if target and None not in (target["x"], target["y"]):
        dx, dy = target["x"] - length / 2, target["y"] - width / 2
        notes["center_offset"] = round(math.hypot(dx, dy), 3)
        notes["center_dx"], notes["center_dy"] = round(dx, 3), round(dy, 3)
        notes["center_ratio"] = (round(target["x"] / length * 100), round(target["y"] / width * 100))
    notes["geometric_center"] = (round(length / 2, 3), round(width / 2, 3))
    return notes


def _recommendation(project, rows):
    """현재 행(사용자가 고친 좌표 포함)으로 중앙 센서 후보를 계산한다. 추천만 하며 저장하지 않는다."""
    length = float(project.length_m) if project.length_m is not None else None
    width = float(project.width_m) if project.width_m is not None else None
    return recommend_center([{key: row[key] for key in ("label", "x", "y", "included", "rows", "location")} for row in rows], length, width)


@require_http_methods(["GET", "POST"])
def sensors_step(request, pk):
    project = get_object_or_404(AnalysisProject, pk=pk)
    if response := _require(project, 4):
        return response
    dataset = _dataset(project)
    requested = request.POST.get("period") or request.GET.get("period")
    period_index = int(requested) if requested and requested.isdigit() else project.period_index
    period = dataset.period(period_index)
    rows = _sensor_rows(project, dataset, period)
    labels = [row["label"] for row in rows]
    center = request.POST.get("center", project.center_label) if request.method == "POST" else project.center_label
    decision = request.POST.get("center_decision", "") if request.method == "POST" else ""
    errors = []
    center_source = AnalysisProject.CenterSource.MANUAL
    if request.method == "POST":
        house = _house(project)
        for row in rows:
            try:
                coordinates = [_parse_coordinate(request.POST.get(f"{axis}_{row['index']}")) for axis in "xyz"]
            except ValueError:
                row["error"] = "좌표는 숫자로 입력해 주세요."
                continue
            row["x"], row["y"], row["z"] = coordinates
            row["included"] = request.POST.get(f"include_{row['index']}") == "on"
            given = [value is not None for value in coordinates]
            if any(given) and not all(given):
                row["error"] = "X·Y·Z를 모두 입력하거나 모두 비워 주세요."
            elif all(given):
                try:
                    validate_position(house, coordinates)
                except ValueError as exc:
                    row["error"] = f"온실 밖 좌표입니다. {exc}"
        recommendation = _recommendation(project, rows)
        if recommendation["status"] == "ok":
            if decision == "accept":
                shown = request.POST.get("recommended", "")
                if shown and shown != recommendation["sensor"]:
                    errors.append(f"입력한 좌표 기준으로 추천 센서가 {recommendation['sensor']}(으)로 바뀌었습니다. 추천 결과를 다시 확인해 주세요.")
                center = recommendation["sensor"]
                center_source = AnalysisProject.CenterSource.RECOMMENDED
            elif decision != "manual":
                errors.append(f"온실 중심과 가장 가까운 센서는 {recommendation['sensor']}입니다. 실제 중앙 센서가 맞는지 '네' 또는 '아니요'로 확인해 주세요.")
        if center not in labels:
            errors.append("중앙 센서를 하나 선택해 주세요.")
        else:
            center_row = rows[labels.index(center)]
            if not center_row["included"]:
                errors.append("중앙 센서는 분석에 포함해야 합니다.")
            if center_row["rows"] == 0:
                errors.append(f"{center}은(는) 이 기간에 측정 행이 없습니다.")
        others = [row for row in rows if row["included"] and row["label"] != center and row["rows"]]
        if len(others) < 2:
            errors.append("중앙 센서 외에 분석에 포함할 비교 센서가 2개 이상 필요합니다.")
        if request.POST.get("confirm") != "on":
            errors.append("중앙 센서가 실제로 온실 중앙에 설치되어 있는지 현장 기록과 대조한 뒤 확인란을 선택해 주세요.")
        if not errors and not any(row["error"] for row in rows):
            for row in rows:
                record = row["record"]
                record.x, record.y, record.z, record.included = row["x"], row["y"], row["z"], row["included"]
                record.save(update_fields=["x", "y", "z", "included"])
            project.center_label = center
            project.center_source = center_source
            project.period_index = period.index
            project.sensors_confirmed = True
            if project.start_date and not period.start.date() <= project.start_date <= period.end.date():
                project.start_date = None
            if project.end_date and not period.start.date() <= project.end_date <= period.end.date():
                project.end_date = None
            project.save()
            return redirect("studies:analysis", project.pk)
    elif period.index != project.period_index and project.sensors_confirmed:
        messages.info(request, "다른 위치 구간을 보고 있습니다. 저장하면 이 구간으로 분석합니다.")
    notes = _geometry_notes(project, rows, center)
    recommendation = _recommendation(project, rows)
    if request.method == "GET" and recommendation["status"] == "ok" and project.center_source == AnalysisProject.CenterSource.RECOMMENDED and project.center_label == recommendation["sensor"]:
        decision = "accept"
    distances = {item["label"]: item["distance"] for item in recommendation["distances"]}
    for row in rows:
        row["distance"] = distances.get(row["label"])
    scene = {
        "length": float(project.length_m), "width": float(project.width_m), "height": float(project.height_m), "shape": project.shape,
        "center": center,
        "sensors": [{"index": row["index"], "label": row["label"], "x": row["x"], "y": row["y"], "z": row["z"], "csv": row["csv"], "included": row["included"], "location": row["location"], "rows": row["rows"]} for row in rows],
        "locationCenter": recommendation["location_center"],
    }
    status = 400 if errors or any(row["error"] for row in rows) else 200
    return render(request, "studies/sensors.html", _context(
        project, 4, rows=rows, center=center, periods=dataset.periods, period=period, errors=errors, notes=notes, scene=scene,
        recommendation=recommendation, decision=decision,
        has_csv_coordinates=any(row["has_csv"] for row in rows),
    ), status=status if request.method == "POST" else 200)


def _analysis_inputs(project, dataset):
    period = dataset.period(project.period_index)
    stored = {(item.label, item.segment): item for item in project.sensors.all()}
    included = [sensor for sensor in dataset.sensors if getattr(stored.get((sensor, period.segments[sensor].index)), "included", True)]
    others = [sensor for sensor in included if sensor != project.center_label]
    return period, others, stored


def _run(project, dataset, bin_minutes=engine.DEFAULT_BIN_MINUTES, use_offsets=True):
    period, others, stored = _analysis_inputs(project, dataset)
    offsets = project.offsets if (use_offsets and not project.is_colocated) else None
    result = engine.run(
        dataset, period, center=project.center_label, others=others, data_kind=project.data_kind,
        tolerances={"temperature": project.temperature_tolerance, "humidity": project.humidity_tolerance},
        bin_minutes=bin_minutes, min_valid_days=project.min_valid_days,
        min_slots_per_day=project.min_slots_per_day, min_slots_half_hour=project.min_slots_per_half_hour,
        start_date=project.start_date, end_date=project.end_date,
        valid_ratio=None if project.valid_ratio_percent is None else project.valid_ratio_percent / 100,
        align_tolerance_minutes=project.align_tolerance_minutes,
        range_tolerances={"temperature": project.temperature_range_tolerance, "humidity": project.humidity_range_tolerance},
        cancel_threshold=None if project.cancel_threshold_percent is None else project.cancel_threshold_percent / 100,
        offsets=offsets,
    )
    return period, result, stored


def _colocated_projects(project):
    """기기 편차를 가져올 수 있는 근접 배치 프로젝트(센서 확인까지 마친 것)."""
    return AnalysisProject.objects.filter(experiment_design=AnalysisProject.Design.COLOCATED, sensors_confirmed=True).exclude(pk=project.pk)


def _save_offsets(request, project, dataset):
    """'기기 편차를 잰 자료가 있나요?' 답을 저장한다. 근접 배치 프로젝트 · 직접 입력 · 없음."""
    mode = request.POST.get("offset_mode")
    if mode == "project":
        source = _colocated_projects(project).filter(pk=request.POST.get("offset_project") or 0).first()
        if source is None:
            messages.error(request, "근접 배치 프로젝트를 골라 주세요.")
            return
        try:
            pairwise = _pairwise(source, _dataset(source))
        except ValueError as exc:
            messages.error(request, f"근접 배치 결과를 계산하지 못했습니다: {exc}")
            return
        offsets = engine.offsets_from_pairwise(pairwise)
        label = f"근접 배치 「{source.name or source.pk}」 {pairwise['start']} ~ {pairwise['end']}"
    elif mode == "manual":
        offsets, bad = {}, []
        for variable in ("temperature", "humidity"):
            for sensor in dataset.sensors:
                raw = (request.POST.get(f"offset_{variable}_{sensor}") or "").strip()
                if not raw:
                    continue
                try:
                    offsets.setdefault(variable, {})[sensor] = float(raw)
                except ValueError:
                    bad.append(f"{sensor} {raw}")
        if bad:
            messages.error(request, "숫자가 아닌 편차가 있습니다: " + ", ".join(bad))
            return
        label = "직접 입력"
    else:
        offsets, label = None, ""
    project.offsets = offsets or None
    project.offset_source = label if offsets else ""
    project.save(update_fields=["offsets", "offset_source", "updated_at"])
    messages.info(request, "기기 편차를 빼고 다시 판정했습니다." if offsets else "기기 편차 보정 없이 분석합니다.")


def _recommended(project, dataset):
    """이 프로젝트 자료(현재 위치 구간)의 기록 분해능으로 권장 기본값을 계산한다."""
    period = dataset.period(project.period_index)
    frame = dataset.period_frame(period)
    resolutions = {variable: engine._resolution(frame[variable]) for variable in ("temperature", "humidity")}
    return engine.recommended_criteria(resolutions)


def _apply_defaults(project, dataset):
    """권장 기본값을 네 기준에 채운다. 사용자가 정한 값(custom)에는 호출하지 않는다."""
    recommended = _recommended(project, dataset)
    for name, value in recommended["values"].items():
        setattr(project, name, value)
    project.criteria_defaults = recommended
    project.criteria_state = AnalysisProject.CriteriaState.DEFAULT
    project.save(update_fields=[*engine.CRITERIA_FIELDS, "criteria_defaults", "criteria_state", "updated_at"])
    return recommended


def _pairwise(project, dataset):
    period, others, stored = _analysis_inputs(project, dataset)
    sensors = [project.center_label, *others]
    return engine.pairwise_offsets(dataset, period, sensors, data_kind=project.data_kind, skip_minutes=project.stabilization_minutes or 0,
                                   start_date=project.start_date, end_date=project.end_date, align_tolerance_minutes=project.align_tolerance_minutes)


@require_http_methods(["GET", "POST"])
def analysis_step(request, pk):
    project = get_object_or_404(AnalysisProject, pk=pk)
    if response := _require(project, 5):
        return response
    dataset = _dataset(project)
    period = dataset.period(project.period_index)
    bin_minutes = engine.parse_bin_minutes(request.POST.get("bin") if request.method == "POST" else request.GET.get("bin"))
    if request.method == "POST" and request.POST.get("action") == "restore_defaults":
        # '기본값 복원': 네 기준만 권장값으로 되돌린다. 고급 설정(유효일·기간 등)은 건드리지 않는다.
        _apply_defaults(project, dataset)
        messages.info(request, "판정 기준을 권장 기본값(예시 운영 기준)으로 되돌렸습니다.")
        return redirect(reverse("studies:analysis", args=[project.pk]) + f"?bin={bin_minutes}#settings")
    if request.method == "POST" and request.POST.get("action") == "offsets":
        _save_offsets(request, project, dataset)
        return redirect(reverse("studies:analysis", args=[project.pk]) + f"?bin={bin_minutes}#checkmap")
    if request.method == "GET" and project.criteria_state == AnalysisProject.CriteriaState.PENDING:
        if project.criteria_unset:
            # 새 프로젝트: 처음 결과를 볼 때 한 번만 권장값을 채운다. 이후에는 사용자가 바꾼 값을 덮어쓰지 않는다.
            _apply_defaults(project, dataset)
            messages.info(request, "판정 기준에 권장 기본값을 넣었습니다. 과학적으로 검증된 기준이 아닌 예시 운영 기준이며, 아래 '판정 기준'에서 바꿀 수 있습니다.")
        else:
            # 어떤 경로로든 값이 이미 들어 있으면 사용자 값으로 본다(덮어쓰지 않음).
            project.criteria_state = AnalysisProject.CriteriaState.CUSTOM
            project.save(update_fields=["criteria_state", "updated_at"])
    if not project.criteria_defaults:
        project.criteria_defaults = _recommended(project, dataset)  # 화면 비교용(저장하지 않음)
    form = SettingsForm(request.POST or None, instance=project, period=period)
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect(reverse("studies:analysis", args=[project.pk]) + f"?bin={bin_minutes}#timetable")
    result, error, pairwise = None, "", None
    checkmap, checkmap_raw, changes = [], [], []
    try:
        period, result, stored = _run(project, dataset, bin_minutes)
        checkmap = engine.checkmap(result)
        if project.is_colocated:
            pairwise = _pairwise(project, dataset)
        elif result.get("offsets"):
            _, raw, _ = _run(project, dataset, bin_minutes, use_offsets=False)
            checkmap_raw = engine.checkmap(raw)
            changes = engine.compare_checkmaps(checkmap_raw, checkmap)
    except ValueError as exc:
        error = str(exc)
        stored = {}
    positions = {}
    for sensor in dataset.sensors:
        record = stored.get((sensor, period.segments[sensor].index))
        positions[sensor] = {"location": period.segments[sensor].location, "x": getattr(record, "x", None), "y": getattr(record, "y", None), "z": getattr(record, "z", None)}
    chart = None
    if result:
        chart = {
            "center": result["center"], "others": result["others"], "othersCount": result["others_count"],
            "binMinutes": result["bin_minutes"], "slotsPerBin": result["slots_per_bin"], "minSlots": result["min_slots"],
            "intervalMinutes": result["interval_minutes"], "intervalLabel": result["interval_label"],
            "cancelThreshold": result["cancel_threshold"], "cancelNote": result["cancel_note_threshold"], "cancelNames": engine.CANCEL_NAMES,
            "timeseries": result["timeseries"],
            "variables": {key: {"label": v["label"], "unit": v["unit"], "tolerance": v["tolerance"], "rangeTolerance": v["range_tolerance"], "resolution": v["resolution"], "bins": [{k: item[k] for k in CHART_BIN_KEYS} for item in v["bins"]]} for key, v in result["variables"].items()},
        }
    return render(request, "studies/analysis.html", _context(
        project, 5, form=form, result=result, error=error, period=period, periods=dataset.periods, positions=positions, chart=chart,
        timetable=_timetable(result) if result else [], bin_minutes=bin_minutes, bin_options=engine.BIN_OPTIONS,
        pairwise=pairwise, recommended=(project.criteria_defaults or {}).get("values") or {},
        cancel_names=engine.CANCEL_NAMES, cancel_full=engine.CANCEL_FULL,
        checkmap=checkmap, checkmap_raw=checkmap_raw, changes=changes,
        check_total=sum(row["blind"] + row["halluc"] for row in checkmap),
        colocated_projects=[] if project.is_colocated else _colocated_projects(project), offset_sensors=dataset.sensors,
    ), status=200 if request.method == "GET" else 400)


CHART_BIN_KEYS = (
    "index", "label", "start", "end", "hour", "minute", "rmse", "mae", "bias", "max_abs", "n", "expected", "days", "valid_days",
    "computable", "judgeable", "status", "status_label", "spread_mean", "spread_max", "spread_max_at", "spread_max_count",
    "spread_high", "spread_low", "pairs", "daily_rmse_min", "daily_rmse_max", "daily", "relative",
    "short", "rmse_text", "spread_text", "spread_over_ratio", "max_slots_per_day", "min_slots", "indiv_mean", "cancel_mean",
    "cancel_max", "cancel_max_at", "cancel_share", "opposite_slots", "opposite_ratio", "cancel_dominant", "daily_bias_cancel",
    "range_status", "range_label", "range_short", "spatial_reasons", "spatial_check",
    "spatial_flags", "date_cancel_share", "date_cancel_dominant",
    # GSO 4.13.1: 상쇄 단계·분해능 주의·크기
    "cancel_tier", "cancel_resolution_caution", "date_cancel_tier", "date_cancel_resolution_caution", "date_cancel_size",
    "date_cancel_net", "date_cancel_days", "resolution_watch", "cancel_hidden_by_exceed",
)


def _timetable(result):
    temperature, humidity = result["variables"]["temperature"], result["variables"]["humidity"]
    return [{"index": spec["index"], "label": spec["label"], "start": spec["start"], "end": spec["end"], "range": spec["label"], "temperature": temperature["bins"][spec["index"]], "humidity": humidity["bins"][spec["index"]]} for spec in result["bins"]]


def export(request, pk, kind):
    project = get_object_or_404(AnalysisProject, pk=pk)
    if kind not in {"hourly", "timeseries", "pairs"} or not project.sensors_confirmed:
        raise Http404("내보낼 결과가 없습니다.")
    if kind == "pairs":
        try:
            table = engine.pairwise_table(_pairwise(project, _dataset(project)))
        except ValueError as exc:
            raise Http404(str(exc)) from exc
        filename = f"{'DEMO_' if project.is_demo else ''}{project.name or project.pk}_근접배치_센서쌍별차이.csv"
        response = HttpResponse(table.to_csv(index=False).encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f"attachment; filename=\"gso_{project.pk}_pairs.csv\"; filename*=UTF-8''{quote(filename)}"
        return response
    bin_minutes = engine.parse_bin_minutes(request.GET.get("bin"))
    try:
        _, result, _ = _run(project, _dataset(project), bin_minutes)
    except ValueError as exc:
        raise Http404(str(exc)) from exc
    table = engine.bin_table(result) if kind == "hourly" else engine.timeseries_table(result)
    prefix = "DEMO_" if project.is_demo else ""
    filename = f"{prefix}{project.name or project.pk}_{'시간대별' if kind == 'hourly' else '시계열'}_{result['bin_label']}_측정간격{result['interval_label']}.csv"
    response = HttpResponse(table.to_csv(index=False).encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f"attachment; filename=\"gso_{project.pk}_{kind}_{bin_minutes}min.csv\"; filename*=UTF-8''{quote(filename)}"
    return response
