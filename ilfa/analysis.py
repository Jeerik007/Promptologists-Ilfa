import random
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal

from ilfa.model import Visit
from ilfa.rules import Candidate, RULES, documented, first_return_time


RETURN_WINDOW = 90
PILOT_WINDOW = 60
PILOT_SEED = 4187
MONEY_ZERO = Decimal(0)


def analyze(visits: list[Visit], groups: dict[str, list[Visit]], observation_end: date,
            queue: list[Candidate], regular_min: int = 3, high_threshold: float = 50_000) -> dict:
    months = defaultdict(lambda: {"cards": 0, "with_services": 0, "revenue": MONEY_ZERO})
    services = defaultdict(lambda: {"rows": 0, "known": 0, "revenue": MONEY_ZERO})
    patients = {}
    checks = []
    followup_eligible = followup_returned = regular = empty = unnamed_amounts = 0
    for patient, history in groups.items():
        with_services = documented(history)
        amounts = [v.revenue for v in history if v.revenue is not None]
        lifetime = sum(amounts, MONEY_ZERO) if amounts else None
        visit_days = len({v.day for v in with_services})
        patients[patient] = {"visit_days": visit_days, "revenue": lifetime}
        if with_services:
            first_day = with_services[0].day
            for visit in with_services:
                if visit.day > first_day and visit.revenue is not None:
                    checks.append(visit.revenue)
        if lifetime is not None and lifetime >= high_threshold and visit_days >= regular_min:
            regular += 1
        if with_services and with_services[0].day <= observation_end - timedelta(days=RETURN_WINDOW):
            followup_eligible += 1
            days = first_return_time(with_services)
            followup_returned += int(days is not None and days <= RETURN_WINDOW)

    for visit in visits:
        monthly = months[visit.day.strftime("%Y-%m")]
        monthly["cards"] += 1
        monthly["with_services"] += bool(visit.documented_services)
        empty += not visit.documented_services
        revenue = visit.revenue
        if revenue is not None:
            monthly["revenue"] += revenue
        for line in visit.services:
            service = services[line.name or "Название отсутствует"]
            service["rows"] += 1
            if line.amount is not None:
                service["revenue"] += line.amount
                service["known"] += 1
                unnamed_amounts += line.name is None

    segment_counts = Counter(c.action.rule for c in queue)
    observed_ltv = [p["revenue"] for p in patients.values() if p["revenue"] is not None]
    return {
        "months": dict(sorted(months.items())),
        "services": dict(sorted(services.items(), key=lambda p: (-p[1]["revenue"], p[0]))),
        "patients": patients,
        "known_patient_revenue": len(observed_ltv),
        "avg_patient_revenue": sum(observed_ltv, MONEY_ZERO) / len(observed_ltv) if observed_ltv else None,
        "known_checks": len(checks),
        "avg_check": sum(checks, MONEY_ZERO) / len(checks) if checks else None,
        "total_revenue": sum((m["revenue"] for m in months.values()), MONEY_ZERO),
        "empty_cards": empty,
        "unnamed_amounts": unnamed_amounts,
        "followup_eligible": followup_eligible,
        "followup_returned": followup_returned,
        "regular": regular,
        "queue": {r: segment_counts[r] for r in RULES},
    }


def assign_pilot(candidates: list[Candidate], seed: int = PILOT_SEED) -> dict[str, str]:
    patients = sorted({c.patient for c in candidates})
    random.Random(seed).shuffle(patients)
    halfway = len(patients) // 2
    return {patient: "Контакт" if i < halfway else "Контроль" for i, patient in enumerate(patients)}


def project_effect(n_contact, average_check, margin, cost_per_contact, lift):
    additional_visits = n_contact * lift
    revenue = additional_visits * average_check
    margin_revenue = revenue * margin
    cost = n_contact * cost_per_contact
    return additional_visits, revenue, cost, margin_revenue - cost
