"""GSO 4.13.1: 판정 기준 기본값 상태, 상쇄 우세 기준, 실험 설계 메타데이터.

기존 프로젝트는 criteria_state = custom 으로 둔다. 사용자가 4.13에서 정한 기준(또는 미설정 상태)을
자동 기본값으로 덮어쓰지 않기 위해서다. 새 프로젝트만 pending 으로 시작해 5단계 첫 화면에서 권장값을 채운다.
"""
import django.core.validators
from django.db import migrations, models


def keep_existing(apps, schema_editor):
    Project = apps.get_model("studies", "AnalysisProject")
    Project.objects.all().update(criteria_state="custom")


class Migration(migrations.Migration):

    dependencies = [
        ("studies", "0003_gso_4_13"),
    ]

    operations = [
        migrations.AddField(
            model_name="analysisproject",
            name="criteria_state",
            field=models.CharField(choices=[("pending", "기본값 미적용"), ("default", "권장 기본값(예시 운영 기준)"), ("custom", "사용자 지정")], default="pending", max_length=10, verbose_name="판정 기준 상태"),
        ),
        migrations.AddField(
            model_name="analysisproject",
            name="criteria_defaults",
            field=models.JSONField(blank=True, default=dict, verbose_name="마지막으로 계산한 권장 기본값"),
        ),
        migrations.AddField(
            model_name="analysisproject",
            name="cancel_threshold_percent",
            field=models.PositiveSmallIntegerField(blank=True, null=True, validators=[django.core.validators.MinValueValidator(20), django.core.validators.MaxValueValidator(90)], verbose_name="상쇄 우세 기준(%)"),
        ),
        migrations.AddField(
            model_name="analysisproject",
            name="experiment_design",
            field=models.CharField(blank=True, choices=[("", "미지정"), ("mixed", "위치·높이 모두 다름 (1주차형)"), ("same_height", "높이 동일 · 수평 위치 다름 (공간 차이)"), ("colocated", "높이 동일 · 근접 배치 (기기 간 편차 확인)")], default="", max_length=12, verbose_name="실험 설계"),
        ),
        migrations.AddField(
            model_name="analysisproject",
            name="experiment_note",
            field=models.TextField(blank=True, verbose_name="실험 메모(높이·간격·안정화·시각 동기화 등)"),
        ),
        migrations.AddField(
            model_name="analysisproject",
            name="stabilization_minutes",
            field=models.PositiveSmallIntegerField(blank=True, null=True, validators=[django.core.validators.MaxValueValidator(720)], verbose_name="안정화 제외 시간(분, 근접 배치)"),
        ),
        migrations.RunPython(keep_existing, migrations.RunPython.noop),
    ]
