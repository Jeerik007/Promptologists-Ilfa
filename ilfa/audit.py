import argparse
import json
from collections import Counter
from pathlib import Path

from ilfa.analysis import analyze, assign_pilot, project_effect
from ilfa.importer import read_xls_batch, read_xlsx
from ilfa.rules import REVIEW, calibration, contact_queue, group_visits


def audit(workbook: Path, xls: Path | None) -> dict:
    visits = read_xlsx(workbook)
    if not visits:
        raise ValueError("Нет карточек для анализа")
    start, end = min(v.day for v in visits), max(v.day for v in visits)
    groups = group_visits(visits)
    threshold, intervals, eligible = calibration(groups, end)
    queue = contact_queue(groups, end, threshold)
    metrics = analyze(visits, groups, end, queue)
    groups_pilot = Counter(assign_pilot([c for c in queue if c.action.rule != REVIEW]).values())
    check = round(metrics["avg_check"] or 0)
    report = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "cards": len(visits),
        "patients": len(groups),
        "overlapping_rules": sum(bool(c.other) for c in queue),
        "return_threshold_days": threshold,
        "calibration_eligible": eligible,
        "calibration_returns": len(intervals),
        "calibration_bins": {
            f"{a + 1}–{b}": sum(a < days <= b for days in intervals)
            for a, b in zip([0, 7, 14, 30, 60, 90, 120, 150], [7, 14, 30, 60, 90, 120, 150, 180])
        },
        **{k: v for k, v in metrics.items() if k not in {"patients", "services"}},
        "pilot_groups": dict(groups_pilot),
        "pilot_default_check": check,
        "pilot_scenarios": [
            (lift, *project_effect(groups_pilot["Контакт"], check, .45, 60, lift))
            for lift in (.02, .05, .08)
        ],
    }
    if xls:
        xls_visits = read_xls_batch([xls])
        xlsx_index = {v.id: v for v in visits}
        xls_index = {v.id: v for v in xls_visits}
        intersection = xlsx_index.keys() & xls_index.keys()
        report["reconciliation"] = {
            "xls_files": len(xls_visits),
            "ids_in_both": len(intersection),
            "xlsx_only": len(xlsx_index.keys() - xls_index.keys()),
            "xls_only": len(xls_index.keys() - xlsx_index.keys()),
            "mismatched_cards": sum(xls_index[i] != xlsx_index[i] for i in intersection),
        }
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Проверка источников и расчёт показателей защиты")
    parser.add_argument("--xlsx", type=Path, required=True)
    parser.add_argument("--xls", type=Path, help="Папка с распакованными карточками")
    args = parser.parse_args()
    print(json.dumps(audit(args.xlsx, args.xls), ensure_ascii=False, default=str, indent=2))
