from django import forms

from greenhouses.models import Greenhouse

from .models import AnalysisProject


class UploadForm(forms.Form):
    file = forms.FileField(label="CSV 파일")


class NameForm(forms.ModelForm):
    """분석 이름과 실험 설계 메타데이터. 실험마다 프로젝트를 따로 만들고 설계를 적어 분석을 섞지 않는다."""

    class Meta:
        model = AnalysisProject
        fields = ["name", "experiment_design", "experiment_note", "stabilization_minutes"]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "예: 19번 단동온실 · 11월 1주차", "autofocus": True, "maxlength": 120}),
            "experiment_design": forms.RadioSelect(),
            "experiment_note": forms.Textarea(attrs={"rows": 3, "placeholder": "예: 바닥 위 1.2 m 통일 · 센서 간격 15 cm · 복사 가림막 없음 · 시작 후 60분 안정화 · 휴대폰 시각 동기화 확인"}),
            "stabilization_minutes": forms.NumberInput(attrs={"min": "0", "max": "720", "step": "1", "placeholder": "0"}),
        }
        labels = {"experiment_design": "실험 설계", "experiment_note": "실험 메모 (선택)", "stabilization_minutes": "안정화 제외 시간 (분, 근접 배치에서만 사용)"}
        help_texts = {
            "experiment_design": "근접 배치는 기기 간 편차 확인용입니다. 이 경우 공간 차이(일치도·상쇄) 판정을 하지 않고 센서 쌍별 차이만 보여 줍니다.",
            "stabilization_minutes": "센서를 옮긴 직후 값이 안정될 때까지의 시간입니다. 근접 배치 분석에서 기간 시작부터 이 시간의 관측을 뺍니다.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["experiment_design"].required = False
        self.fields["experiment_design"].choices = AnalysisProject.Design.choices

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if not name:
            raise forms.ValidationError("분석 이름을 입력해 주세요.")
        return name


class GreenhouseForm(forms.ModelForm):
    class Meta:
        model = AnalysisProject
        fields = ["length_m", "width_m", "height_m", "shape"]
        widgets = {
            "length_m": forms.NumberInput(attrs={"min": "0.1", "max": "500", "step": "0.01", "inputmode": "decimal"}),
            "width_m": forms.NumberInput(attrs={"min": "0.1", "max": "500", "step": "0.01", "inputmode": "decimal"}),
            "height_m": forms.NumberInput(attrs={"min": "0.1", "max": "500", "step": "0.01", "inputmode": "decimal"}),
            "shape": forms.RadioSelect(choices=Greenhouse.Shape.choices),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("length_m", "width_m", "height_m", "shape"):
            self.fields[name].required = True
        self.fields["shape"].choices = Greenhouse.Shape.choices


TOLERANCE_ATTRS = {"step": "0.01", "min": "0.01", "placeholder": "미설정", "inputmode": "decimal"}
BASIC_FIELDS = ("temperature_tolerance", "humidity_tolerance", "temperature_range_tolerance", "humidity_range_tolerance")
ADVANCED_FIELDS = ("min_valid_days", "valid_ratio_percent", "start_date", "end_date", "align_tolerance_minutes", "cancel_threshold_percent")
HELP = {
    "temperature_tolerance": "중앙과 비교 센서 평균의 차이(RMSE)가 이 값 이하이면 '이내'입니다. 비우면 판정하지 않습니다.",
    "humidity_tolerance": "습도 차이는 %p(퍼센트포인트)로 적습니다. 비우면 판정하지 않습니다.",
    "temperature_range_tolerance": "같은 시각 가장 높은 센서와 가장 낮은 센서의 차이(구간 평균) 기준입니다. 비우면 범위는 값만 보여 줍니다.",
    "humidity_range_tolerance": "평균에 가려진 지점 간 차이를 따로 판정할 때 씁니다. 비우면 판정하지 않습니다.",
    "cancel_threshold_percent": "평균에서 사라진 차이가 이 비율을 넘으면 센서 간 상쇄·날짜 간 상쇄 '우세' 배지를 붙입니다. 비우면 50%(사라진 차이 > 남은 차이). 30% 초과~기준 이하는 '참고'로 상세 화면에만 보입니다.",
    "min_valid_days": "유효일이 이 일수보다 적은 시간대는 판정을 보류합니다. 기본 2일.",
    "valid_ratio_percent": "그 시간대에 측정 가능한 횟수 중 몇 % 이상 기록된 날을 '유효일'로 볼지 정합니다. 비우면 50%(5분 자료의 기존 기준 포함).",
    "start_date": "비우면 이 위치 구간의 처음부터 분석합니다.",
    "end_date": "비우면 이 위치 구간의 끝까지 분석합니다.",
    "align_tolerance_minutes": "센서마다 기록 시각이 조금 다를 때, 이 차이 안의 값만 같은 시각으로 봅니다. 비우면 측정 간격의 20%.",
}


class SettingsForm(forms.ModelForm):
    """판정 기준. 허용 오차는 사용자가 정하는 기준이며 통계적 표준이 아니다.

    - 기본 설정: 일치도 RMSE 허용 오차(온도·습도), 선택적인 센서 간 범위 기준
    - 고급 설정: 최소 유효일, 유효일 관측 충족 기준(%), 분석 기간, 시각 정렬 허용 차이
    입력 칸의 min·step은 모델 검증과 같게 맞춘다(4.12까지 습도 칸이 min 0.01·step 0.1이라 2.0·2.5를 거부하던 문제 수정).
    """

    class Meta:
        model = AnalysisProject
        fields = [*BASIC_FIELDS, *ADVANCED_FIELDS]
        widgets = {
            "temperature_tolerance": forms.NumberInput(attrs={**TOLERANCE_ATTRS, "max": "20"}),
            "humidity_tolerance": forms.NumberInput(attrs={**TOLERANCE_ATTRS, "max": "50"}),
            "temperature_range_tolerance": forms.NumberInput(attrs={**TOLERANCE_ATTRS, "max": "50", "placeholder": "선택"}),
            "humidity_range_tolerance": forms.NumberInput(attrs={**TOLERANCE_ATTRS, "max": "100", "placeholder": "선택"}),
            "min_valid_days": forms.NumberInput(attrs={"min": "1", "max": "60", "step": "1"}),
            "valid_ratio_percent": forms.NumberInput(attrs={"min": "10", "max": "100", "step": "1", "placeholder": "50 (자동)"}),
            "align_tolerance_minutes": forms.NumberInput(attrs={"min": "0", "max": "60", "step": "0.1", "placeholder": "자동", "inputmode": "decimal"}),
            "cancel_threshold_percent": forms.NumberInput(attrs={"min": "20", "max": "90", "step": "1", "placeholder": "50 (기본)"}),
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }
        labels = {
            "temperature_tolerance": "온도 RMSE 허용 기준 (°C)",
            "humidity_tolerance": "습도 RMSE 허용 기준 (%p)",
            "temperature_range_tolerance": "온도 센서 간 범위 기준 (°C, 선택)",
            "humidity_range_tolerance": "습도 센서 간 범위 기준 (%p, 선택)",
            "min_valid_days": "판정에 필요한 최소 유효일",
            "valid_ratio_percent": "유효일 관측 충족 기준 (%)",
            "start_date": "분석 시작일",
            "end_date": "분석 종료일",
            "align_tolerance_minutes": "시각 정렬 허용 차이 (분)",
            "cancel_threshold_percent": "상쇄 '우세' 기준 (%)",
        }

    def save(self, commit=True):
        """사용자가 저장한 값은 그대로 둔다. 네 기준이 마지막 권장값과 모두 같을 때만 '기본값' 상태로 본다."""
        self.instance.settings_version = "4.13"
        defaults = (self.instance.criteria_defaults or {}).get("values") or {}
        same = bool(defaults) and all(self.cleaned_data.get(name) == defaults.get(name) for name in BASIC_FIELDS)
        self.instance.criteria_state = AnalysisProject.CriteriaState.DEFAULT if same else AnalysisProject.CriteriaState.CUSTOM
        return super().save(commit=commit)

    def field_origin(self, name):
        """기본 설정 칸 옆에 보일 출처: 'default'(권장 기본값과 같음) · 'custom'(사용자 수정) · 'unset'(비어 있음)."""
        value = getattr(self.instance, name)
        if value is None:
            return "unset"
        defaults = (self.instance.criteria_defaults or {}).get("values") or {}
        return "default" if defaults.get(name) == value else "custom"

    @property
    def basic_rows(self):
        defaults = (self.instance.criteria_defaults or {}).get("values") or {}
        return [{"field": self[name], "origin": self.field_origin(name), "default": defaults.get(name)} for name in BASIC_FIELDS]

    def __init__(self, *args, period=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.period = period
        for name, text in HELP.items():
            if name in self.fields:
                self.fields[name].help_text = text
        if period is not None:
            for name in ("start_date", "end_date"):
                self.fields[name].widget.attrs.update({"min": f"{period.start:%Y-%m-%d}", "max": f"{period.end:%Y-%m-%d}"})

    @property
    def basic_fields(self):
        return [self[name] for name in BASIC_FIELDS]

    @property
    def advanced_fields(self):
        return [self[name] for name in ADVANCED_FIELDS]

    @property
    def advanced_has_errors(self):
        return any(self[name].errors for name in ADVANCED_FIELDS)

    def clean(self):
        data = super().clean()
        start, end = data.get("start_date"), data.get("end_date")
        if start and end and start > end:
            raise forms.ValidationError("분석 시작일이 종료일보다 늦습니다.")
        if self.period is not None:
            low, high = self.period.start.date(), self.period.end.date()
            for name in ("start_date", "end_date"):
                value = data.get(name)
                if value and not low <= value <= high:
                    self.add_error(name, f"이 위치 구간의 날짜 범위({low}~{high}) 안에서 골라 주세요.")
        return data
