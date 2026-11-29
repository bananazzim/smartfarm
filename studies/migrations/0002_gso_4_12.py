"""GSO 4.12: 중앙 센서 지정 방식, 30분 구간 유효일 기준, 판정 기준 저장 버전.

기존 행은 값을 바꾸지 않는다. settings_version은 기존 행에 "4.11"을 넣고, 이후 새 행의 기본값만 "4.12"로 바꾼다.
"""
import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("studies", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="analysisproject",
            name="center_source",
            field=models.CharField(blank=True, choices=[("", "4.11에서 직접 지정"), ("recommended", "좌표 추천을 사용자가 확인"), ("manual", "사용자가 직접 선택")], default="", max_length=12, verbose_name="중앙 센서 지정 방식"),
        ),
        migrations.AddField(
            model_name="analysisproject",
            name="min_slots_per_half_hour",
            field=models.PositiveSmallIntegerField(blank=True, null=True, validators=[django.core.validators.MinValueValidator(1), django.core.validators.MaxValueValidator(6)], verbose_name="하루 최소 관측 수(30분 구간)"),
        ),
        migrations.AddField(
            model_name="analysisproject",
            name="settings_version",
            field=models.CharField(default="4.11", max_length=10, verbose_name="판정 기준 저장 버전"),
        ),
        migrations.AlterField(
            model_name="analysisproject",
            name="settings_version",
            field=models.CharField(default="4.12", max_length=10, verbose_name="판정 기준 저장 버전"),
        ),
        migrations.AlterField(
            model_name="analysisproject",
            name="min_slots_per_day",
            field=models.PositiveSmallIntegerField(default=6, validators=[django.core.validators.MinValueValidator(1), django.core.validators.MaxValueValidator(12)], verbose_name="하루 최소 관측 수(1시간 구간)"),
        ),
    ]
