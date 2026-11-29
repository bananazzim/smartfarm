"""단계형 분석 프로젝트.

프로젝트마다 업로드한 CSV 원문과 온실 치수·센서 좌표를 따로 보관한다.
기존 Greenhouse / Sensor / Measurement 테이블에는 쓰지 않으므로, 프로젝트끼리 또는
기존 DB 데이터와 섞이지 않는다. 분석은 매번 보관한 CSV 원문에서 다시 계산한다.
"""
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from greenhouses.models import Greenhouse


class AnalysisProject(models.Model):
    class Kind(models.TextChoices):
        MEASURED = "measured", "실측 CSV"
        DEMO = "demo", "DEMO 예시"

    class CenterSource(models.TextChoices):
        LEGACY = "", "4.11에서 직접 지정"
        RECOMMENDED = "recommended", "좌표 추천을 사용자가 확인"
        MANUAL = "manual", "사용자가 직접 선택"

    class CriteriaState(models.TextChoices):
        PENDING = "pending", "기본값 미적용"
        DEFAULT = "default", "권장 기본값(예시 운영 기준)"
        CUSTOM = "custom", "사용자 지정"

    class Design(models.TextChoices):
        UNSET = "", "미지정"
        MIXED = "mixed", "위치·높이 모두 다름 (1주차형)"
        SAME_HEIGHT = "same_height", "높이 동일 · 수평 위치 다름 (공간 차이)"
        COLOCATED = "colocated", "높이 동일 · 근접 배치 (기기 간 편차 확인)"

    name = models.CharField("분석 이름", max_length=120, blank=True)
    data_kind = models.CharField("데이터 종류", max_length=10, choices=Kind.choices, default=Kind.MEASURED)
    source_filename = models.CharField("원본 파일명", max_length=255)
    source_sha256 = models.CharField("원본 SHA-256", max_length=64)
    source_encoding = models.CharField("원본 인코딩", max_length=20)
    source_text = models.TextField("CSV 원문")
    summary = models.JSONField("업로드 요약", default=dict)

    shape = models.CharField("온실 유형", max_length=12, choices=Greenhouse.Shape.choices, blank=True)
    length_m = models.DecimalField("길이(m)", max_digits=7, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0.1), MaxValueValidator(500)])
    width_m = models.DecimalField("폭(m)", max_digits=7, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0.1), MaxValueValidator(500)])
    height_m = models.DecimalField("높이(m)", max_digits=6, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0.1), MaxValueValidator(500)])

    period_index = models.PositiveSmallIntegerField("위치 구간", default=0)
    center_label = models.CharField("중앙 센서", max_length=80, blank=True)
    center_source = models.CharField("중앙 센서 지정 방식", max_length=12, choices=CenterSource.choices, blank=True, default="")
    sensors_confirmed = models.BooleanField("센서 위치 확인", default=False)

    temperature_tolerance = models.FloatField("온도 허용 오차(°C)", null=True, blank=True, validators=[MinValueValidator(0.01), MaxValueValidator(20)])
    humidity_tolerance = models.FloatField("습도 허용 오차(%p)", null=True, blank=True, validators=[MinValueValidator(0.01), MaxValueValidator(50)])
    min_valid_days = models.PositiveSmallIntegerField("판정 최소 일수", default=2, validators=[MinValueValidator(1), MaxValueValidator(60)])
    # 1시간 구간의 유효일 기준(4.11부터). 30분 구간 기준은 따로 두며, 비우면 1시간 기준과 같은 비율로 자동 환산한다.
    min_slots_per_day = models.PositiveSmallIntegerField("하루 최소 관측 수(1시간 구간)", default=6, validators=[MinValueValidator(1), MaxValueValidator(12)])
    min_slots_per_half_hour = models.PositiveSmallIntegerField("하루 최소 관측 수(30분 구간)", null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(6)])
    # GSO 4.13: 측정 간격과 무관한 유효일 비율, 시각 정렬 허용 차이, 센서 간 범위 기준(선택)
    valid_ratio_percent = models.PositiveSmallIntegerField("유효일 관측 충족 기준(%)", null=True, blank=True, validators=[MinValueValidator(10), MaxValueValidator(100)])
    align_tolerance_minutes = models.FloatField("시각 정렬 허용 차이(분)", null=True, blank=True, validators=[MinValueValidator(0), MaxValueValidator(60)])
    temperature_range_tolerance = models.FloatField("온도 센서 간 범위 기준(°C)", null=True, blank=True, validators=[MinValueValidator(0.01), MaxValueValidator(50)])
    humidity_range_tolerance = models.FloatField("습도 센서 간 범위 기준(%p)", null=True, blank=True, validators=[MinValueValidator(0.01), MaxValueValidator(100)])
    # GSO 4.13.1: 판정 기준 기본값 상태. pending = 아직 채우지 않음(새 프로젝트, 5단계 첫 화면에서 권장값을 채움),
    # default = 권장 기본값을 그대로 씀, custom = 사용자가 정함(빈 칸 = 기준 미설정 포함). 사용자 값은 자동으로 덮어쓰지 않는다.
    criteria_state = models.CharField("판정 기준 상태", max_length=10, choices=CriteriaState.choices, default=CriteriaState.PENDING)
    criteria_defaults = models.JSONField("마지막으로 계산한 권장 기본값", default=dict, blank=True)
    cancel_threshold_percent = models.PositiveSmallIntegerField("상쇄 우세 기준(%)", null=True, blank=True, validators=[MinValueValidator(20), MaxValueValidator(90)])
    experiment_design = models.CharField("실험 설계", max_length=12, choices=Design.choices, blank=True, default="")
    experiment_note = models.TextField("실험 메모(높이·간격·안정화·시각 동기화 등)", blank=True)
    stabilization_minutes = models.PositiveSmallIntegerField("안정화 제외 시간(분, 근접 배치)", null=True, blank=True, validators=[MaxValueValidator(720)])
    # GSO 4.14: 기기 편차 보정. {변수: {센서: 편차}}. 비어 있으면 보정 없이 분석한다(보정 전 결과는 늘 함께 계산).
    offsets = models.JSONField("기기 편차 보정값", null=True, blank=True)
    offset_source = models.CharField("기기 편차 출처", max_length=160, blank=True, default="")
    # 판정 기준(허용 오차 등)을 마지막으로 저장한 GSO 버전. 4.11에서 정한 허용 오차는 다른 RMSE 정의에 맞춘 값이다.
    settings_version = models.CharField("판정 기준 저장 버전", max_length=10, default="4.13")
    start_date = models.DateField("분석 시작일", null=True, blank=True)
    end_date = models.DateField("분석 종료일", null=True, blank=True)

    created_at = models.DateTimeField("생성일", auto_now_add=True)
    updated_at = models.DateTimeField("수정일", auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]
        verbose_name = "분석 프로젝트"
        verbose_name_plural = "분석 프로젝트"

    def __str__(self):
        return self.name or self.source_filename

    @property
    def is_demo(self):
        return self.data_kind == self.Kind.DEMO

    @property
    def has_legacy_settings(self):
        """4.11에서 저장한 허용 오차가 있으면 True(판정 기준 RMSE 정의가 바뀌었음을 알린다)."""
        return self.settings_version not in {"4.12", "4.13"} and (self.temperature_tolerance is not None or self.humidity_tolerance is not None)

    @property
    def has_custom_slot_counts(self):
        """4.12에서 5분 관측 '개수'로 정한 유효일 기준이 있으면 True(5분 자료에서만 그대로 적용)."""
        return self.valid_ratio_percent is None and (self.min_slots_per_day != 6 or self.min_slots_per_half_hour is not None)

    @property
    def is_colocated(self):
        return self.experiment_design == self.Design.COLOCATED

    @property
    def criteria_values(self):
        return {name: getattr(self, name) for name in ("temperature_tolerance", "humidity_tolerance", "temperature_range_tolerance", "humidity_range_tolerance")}

    @property
    def criteria_unset(self):
        return all(value is None for value in self.criteria_values.values())

    @property
    def has_dimensions(self):
        return all(value is not None for value in (self.length_m, self.width_m, self.height_m)) and bool(self.shape)

    @property
    def completed_step(self):
        """마지막으로 끝낸 단계(1~4). 5단계는 결과 화면이다."""
        if not self.name:
            return 1
        if not self.has_dimensions:
            return 2
        if not self.sensors_confirmed:
            return 3
        return 4


class ProjectSensor(models.Model):
    """센서의 위치 구간(segment)별 확인 좌표. CSV 좌표는 원문에서 다시 읽으며 여기에는 사용자가 확정한 값만 둔다."""

    project = models.ForeignKey(AnalysisProject, on_delete=models.CASCADE, related_name="sensors")
    label = models.CharField("센서", max_length=80)
    segment = models.PositiveSmallIntegerField("위치 구간 번호", default=0)
    x = models.FloatField("X(m)", null=True, blank=True)
    y = models.FloatField("Y(m)", null=True, blank=True)
    z = models.FloatField("Z(m)", null=True, blank=True)
    included = models.BooleanField("분석 포함", default=True)

    class Meta:
        ordering = ["project", "label", "segment"]
        constraints = [models.UniqueConstraint(fields=["project", "label", "segment"], name="unique_project_sensor_segment")]
        verbose_name = "프로젝트 센서"
        verbose_name_plural = "프로젝트 센서"

    def __str__(self):
        return f"{self.label} #{self.segment}"
