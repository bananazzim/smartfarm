"""GSO 4.14: 기기 편차 보정값(근접 배치에서 잰 센서별 상대 편차)과 그 출처."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("studies", "0004_gso_4_13_1"),
    ]

    operations = [
        migrations.AddField(
            model_name="analysisproject",
            name="offsets",
            field=models.JSONField(blank=True, null=True, verbose_name="기기 편차 보정값"),
        ),
        migrations.AddField(
            model_name="analysisproject",
            name="offset_source",
            field=models.CharField(blank=True, default="", max_length=160, verbose_name="기기 편차 출처"),
        ),
    ]
