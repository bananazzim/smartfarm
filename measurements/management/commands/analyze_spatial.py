"""실측 온습도 CSV로 중앙 센서 vs 다지점 평균의 시간대별 RMSE·MAE를 계산해 CSV로 저장한다.

사용 예::

    python manage.py analyze_spatial "C:/data/GSO_온습도_5분_1주차.csv"
    python manage.py analyze_spatial week1.csv week2.csv --center 센서2 --out analysis_output/week1-2
    python manage.py analyze_spatial week1.csv --start "2026-11-18 00:00" --end "2026-11-20 23:55"

DB와 웹 화면을 변경하지 않으며 샘플(DEMO) 데이터를 사용하지 않는다.
"""
import json
from datetime import datetime
from pathlib import Path

import pandas as pd
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from measurements.field_csv import DATA_KIND_LABEL, read_field_files
from measurements.spatial import DEFAULT_FREQ, VARIABLES, analyze, detect_center, timeseries_table

ENCODING = "utf-8-sig"  # Excel에서 한글이 깨지지 않도록 BOM 포함


class Command(BaseCommand):
    help = "실측 온습도 CSV로 중앙 센서와 다지점 평균의 시간대별 RMSE·MAE를 계산해 CSV로 저장합니다."

    def add_arguments(self, parser):
        parser.add_argument("paths", nargs="+", help="현장 형식 실측 CSV 파일 경로(여러 개 가능)")
        parser.add_argument("--center", help="중앙 센서 이름. 생략하면 위치에 '중앙'이 들어간 센서를 사용")
        parser.add_argument("--others", nargs="+", help="비교 센서 이름들. 생략하면 중앙 외 모든 센서")
        parser.add_argument("--freq", default=DEFAULT_FREQ, help="시각 정렬 간격 (기본 5min)")
        parser.add_argument("--start", help="분석 시작 시각 (예: 2026-11-18 00:00)")
        parser.add_argument("--end", help="분석 종료 시각 (예: 2026-11-20 23:55)")
        parser.add_argument("--out", help="결과 폴더 (기본 analysis_output/spatial_<실행시각>)")
        parser.add_argument("--decimals", type=int, default=4, help="결과 소수 자릿수 (기본 4)")

    def handle(self, *args, **options):
        paths = [Path(path) for path in options["paths"]]
        for path in paths:
            if not path.is_file():
                raise CommandError(f"파일을 찾을 수 없습니다: {path}")
        try:
            frame, reports = read_field_files(paths)
            center = options["center"] or detect_center(frame)
            if not center:
                raise ValueError("중앙 센서를 자동으로 정하지 못했습니다. --center 센서2 처럼 지정해 주세요.")
            result = analyze(frame, center=center, others=options["others"], freq=options["freq"], start=options["start"], end=options["end"])
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        started = datetime.now()
        out = Path(options["out"]) if options["out"] else Path(settings.BASE_DIR) / "analysis_output" / f"spatial_{started:%Y%m%d_%H%M%S}"
        out.mkdir(parents=True, exist_ok=True)
        decimals = options["decimals"]
        files = []

        def save(table, name):
            target = out / name
            table.round(decimals).to_csv(target, index=False, encoding=ENCODING)
            files.append(name)

        aligned = result["aligned"]
        for variable in VARIABLES:
            data = result["variables"][variable]
            save(data["hourly"], f"hourly_{variable}.csv")
            save(timeseries_table(result, variable), f"timeseries_{variable}.csv")
        save(pd.concat([result["variables"][variable]["pairwise"] for variable in VARIABLES], ignore_index=True), "pairwise_hourly.csv")
        save(aligned.missing, "missing_summary.csv")

        info = self._run_info(result, reports, options, started, files)
        (out / "run_info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        (out / "run_info.txt").write_text(self._run_info_text(info), encoding="utf-8")
        files += ["run_info.json", "run_info.txt"]

        self._print_summary(result, info, out)

    def _run_info(self, result, reports, options, started, files):
        aligned = result["aligned"]
        variables = {}
        for variable, meta in VARIABLES.items():
            data = result["variables"][variable]
            overall = data["hourly"].iloc[-1]
            unit = meta["unit"]
            variables[variable] = {
                "label": meta["label"],
                "unit": unit,
                "complete_slots": data["complete_slots"],
                "excluded_slots": data["excluded_slots"],
                "overall_rmse_center_vs_all": overall[f"RMSE_중앙vs3점평균({unit})"],
                "overall_mae_center_vs_all": overall[f"MAE_중앙vs3점평균({unit})"],
                "overall_rmse_center_vs_others": overall[f"RMSE_중앙vs{result['others_label']}({unit})"],
                "identity_ratio": data["identity_ratio"],
                "identity_max_error": data["identity_max_error"],
            }
        return {
            "data_kind": DATA_KIND_LABEL,
            "sample_data_used": False,
            "generated_at": started.isoformat(timespec="seconds"),
            "sources": [
                {
                    "file": report.path,
                    "sha256": report.sha256,
                    "encoding": report.encoding,
                    "data_rows": report.data_rows,
                    "skipped_lines": len(report.skipped_lines),
                    "skipped_examples": report.skipped_lines[:5],
                    "bad_timestamp_rows": report.bad_timestamp_rows,
                    "blank_values": report.blank_values,
                    "non_numeric_values": report.non_numeric_values,
                }
                for report in reports
            ],
            "center": result["center"],
            "others": result["others"],
            "locations": aligned.locations,
            "freq": aligned.freq,
            "period_start": aligned.slots.min(),
            "period_end": aligned.slots.max(),
            "expected_slots": len(aligned.slots),
            "filters": {"start": options["start"], "end": options["end"]},
            "alignment_notes": aligned.notes,
            "missing_policy": "보간하지 않음. 변수별로 중앙·비교 센서 값이 모두 있는 슬롯만 사용하고 나머지는 제외 슬롯으로 집계.",
            "interpretation_notes": [
                "GSO 4.12 핵심 지표는 RMSE_중앙vs나머지(N-1)점평균(중앙 제외)이다. RMSE_중앙vs3점평균 열은 4.11 방식 참고값이다.",
                "비교 센서 평균은 온실 전체의 참값이 아니라 관측 지점의 평균이다. 결과는 지점 사이의 일치도다.",
                "중앙 센서가 3점 평균에 포함되므로 RMSE_중앙vs3점평균 = (k-1)/k x RMSE_중앙vs나머지평균 (센서 3개면 2/3). 두 값은 독립된 정보가 아니다.",
                "온도(°C)와 상대습도(%)는 별도로 계산했으며 합산하지 않았다.",
                "시간대별 값은 과거 기간의 집계이며 현재 시점의 실시간 편차가 아니다.",
            ],
            "variables": variables,
            "output_files": files,
        }

    @staticmethod
    def _run_info_text(info):
        lines = [
            "GSO 중앙 센서 vs 다지점 평균 시간대별 분석",
            f"데이터 종류: {info['data_kind']} (샘플 데이터 사용 안 함)",
            f"생성 시각: {info['generated_at']}",
            f"분석 기간: {info['period_start']} ~ {info['period_end']} ({info['freq']} 간격, 기대 슬롯 {info['expected_slots']}개)",
            f"중앙 센서: {info['center']} ({info['locations'].get(info['center'], '')})",
            "비교 센서: " + ", ".join(f"{name} ({info['locations'].get(name, '')})" for name in info["others"]),
            "",
            "[입력 파일]",
        ]
        for source in info["sources"]:
            lines.append(f"- {source['file']}")
            lines.append(f"  SHA-256 {source['sha256']} · {source['encoding']} · 측정 행 {source['data_rows']} · 건너뛴 줄 {source['skipped_lines']} · 잘못된 시각 {source['bad_timestamp_rows']}")
            lines.append(f"  빈 값 {source['blank_values']} · 숫자 아님 {source['non_numeric_values']}")
        lines += ["", "[결측 처리]", info["missing_policy"], *info["alignment_notes"], "", "[전체 기간 요약]"]
        for variable in info["variables"].values():
            unit = variable["unit"]
            lines.append(
                f"- {variable['label']}: 사용 슬롯 {variable['complete_slots']} · 제외 슬롯 {variable['excluded_slots']} · "
                f"핵심 RMSE(중앙 vs 나머지평균, 중앙 제외) {variable['overall_rmse_center_vs_others']:.4f}{unit} · "
                f"참고 4.11 RMSE(중앙 vs 3점평균) {variable['overall_rmse_center_vs_all']:.4f}{unit} · MAE {variable['overall_mae_center_vs_all']:.4f}{unit} · "
                f"관계식 {variable['identity_ratio']:.4f}배 확인(최대 오차 {variable['identity_max_error']:.2e})"
            )
        lines += ["", "[해석 주의]", *(f"- {note}" for note in info["interpretation_notes"]), "", "[출력 파일]", *(f"- {name}" for name in info["output_files"])]
        return "\n".join(lines) + "\n"

    def _print_summary(self, result, info, out):
        self.stdout.write(f"데이터: {info['data_kind']} · 샘플 데이터 사용 안 함")
        self.stdout.write(f"기간: {info['period_start']} ~ {info['period_end']} · 중앙 {result['center']} · 비교 {', '.join(result['others'])}")
        label = result["others_label"]
        for variable, meta in VARIABLES.items():
            unit = meta["unit"]
            hourly = result["variables"][variable]["hourly"]
            view = hourly[["시간대", "관측수_n", "제외_슬롯수", f"RMSE_중앙vs{label}({unit})", f"MAE_중앙vs{label}({unit})", f"RMSE_중앙vs3점평균({unit})"]]  # 4.12: 중앙 제외 평균이 핵심, 3점평균은 참고
            self.stdout.write("")
            self.stdout.write(f"[{meta['label']} ({unit})]")
            self.stdout.write(view.round(3).to_string(index=False))
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(f"결과 저장: {out}"))
