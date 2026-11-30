"""Observed economics, comparable cohort windows, and explicit cost scenarios.

Amounts are accruals from the export, not cash receipts. No cost is inferred.
"""
from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from statistics import median

from ilfa.catalog import category
from ilfa.model import Visit
from ilfa.rules import group_visits

ZERO = Decimal(0)


def decimal(value):
    if value is None or value == "":
        return None
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Ожидается число") from exc
    if not result.is_finite():
        raise ValueError("Число должно быть конечным")
    return result


@dataclass(frozen=True)
class ServiceCost:
    materials: Decimal | None = None
    laboratory: Decimal | None = None
    other: Decimal | None = None
    clinician_pct: Decimal | None = None
    minutes: Decimal | None = None

    def __post_init__(self):
        for name in ("materials", "laboratory", "other", "clinician_pct", "minutes"):
            value = decimal(getattr(self, name))
            object.__setattr__(self, name, value)
            if value is not None and value < 0:
                raise ValueError("Затраты и время не могут быть отрицательными")
        if self.clinician_pct is not None and self.clinician_pct > 100:
            raise ValueError("Доля врача должна быть от 0 до 100%")

    def direct_cost(self, amount, quantity):
        if amount is None or quantity is None or quantity <= 0:
            return None
        if any(v is None for v in (self.materials, self.laboratory, self.other, self.clinician_pct)):
            return None
        return quantity * (self.materials + self.laboratory + self.other) + amount * self.clinician_pct / 100


def next_month(day):
    return date(day.year + (day.month == 12), day.month % 12 + 1, 1)


def month_end(day):
    return date(day.year, day.month, monthrange(day.year, day.month)[1])


def month_at(day, age):
    index = day.year * 12 + day.month - 1 + age
    return date(index // 12, index % 12 + 1, 1)


def _stats(values):
    known = [v for v in values if v is not None]
    return {"n": len(values), "known": len(known),
            "mean": sum(known, ZERO) / len(known) if known else None,
            "median": median(known) if known else None}


def observed_economics(visits: list[Visit], observation_end: date, costs=None,
                       fixed_monthly=None, marketing_monthly=None):
    costs = costs or {}
    fixed_monthly, marketing_monthly = decimal(fixed_monthly), decimal(marketing_monthly)
    if any(x is not None and x < 0 for x in (fixed_monthly, marketing_monthly)):
        raise ValueError("Месячные расходы не могут быть отрицательными")
    visits = sorted((v for v in visits if v.day <= observation_end), key=lambda v: (v.day, v.id))
    if not visits:
        return {"empty": True}
    start = visits[0].day
    groups = group_visits(visits)
    service_rows = {}
    months = {}
    cursor = start.replace(day=1)
    while cursor <= observation_end:
        first, last = max(cursor, start), min(month_end(cursor), observation_end)
        months[cursor.strftime("%Y-%m")] = {
            "month": cursor.strftime("%Y-%m"), "days": (last-first).days+1,
            "complete": first == cursor and last == month_end(cursor), "cards": 0,
            "revenue": ZERO, "contribution_known": ZERO, "covered_revenue": ZERO,
            "costed_lines": 0, "revenue_lines": 0, "active": set(), "visit_days": set(),
            "known_day_amounts": defaultdict(lambda: ZERO), "first_observed": set(),
        }
        cursor = next_month(cursor)
    patient_rows = []
    firsts = {}
    for patient, history in groups.items():
        named = [v for v in history if v.documented_services]
        amounts = [v.revenue for v in history if v.revenue is not None]
        total = sum(amounts, ZERO) if amounts else None
        first = named[0].day if named else None
        if first:
            firsts[patient] = first
            months[first.strftime("%Y-%m")]["first_observed"].add(patient)
        patient_rows.append({"patient": patient, "revenue": total,
            "visit_days": len({v.day for v in named}),
            "first": first, "last": history[-1].day,
            "recency": (observation_end-history[-1].day).days,
            "observed_days": (observation_end-first).days+1 if first else None})
    for visit in visits:
        m = months[visit.day.strftime("%Y-%m")]
        m["cards"] += 1
        if visit.revenue is not None:
            m["revenue"] += visit.revenue
        if visit.documented_services:
            m["active"].add(visit.group_key)
            m["visit_days"].add((visit.group_key, visit.day))
            if visit.revenue is not None:
                m["known_day_amounts"][(visit.group_key, visit.day)] += visit.revenue
        for line in visit.services:
            key = line.name or "Название отсутствует"
            r = service_rows.setdefault(key, {"service": key, "category": category(line.name),
                "lines": 0, "known_lines": 0, "revenue": ZERO, "quantity": ZERO,
                "quantity_known": 0, "patients": set(), "visits": set(),
                "costed_lines": 0, "covered_revenue": ZERO, "direct_cost_known": ZERO,
                "minutes_known": ZERO, "timed_costed_lines": 0})
            r["lines"] += 1
            r["patients"].add(visit.group_key)
            r["visits"].add(visit.id)
            if line.quantity is not None:
                r["quantity"] += line.quantity
                r["quantity_known"] += 1
            if line.amount is None:
                continue
            r["known_lines"] += 1
            r["revenue"] += line.amount
            m["revenue_lines"] += 1
            assumption = costs.get(key)
            direct = assumption.direct_cost(line.amount, line.quantity) if assumption else None
            if direct is not None:
                r["costed_lines"] += 1
                r["covered_revenue"] += line.amount
                r["direct_cost_known"] += direct
                m["costed_lines"] += 1
                m["covered_revenue"] += line.amount
                m["contribution_known"] += line.amount-direct
                if assumption.minutes is not None and assumption.minutes > 0:
                    r["minutes_known"] += assumption.minutes*line.quantity
                    r["timed_costed_lines"] += 1
    services = []
    for r in service_rows.values():
        r["patients"], r["visits"] = len(r["patients"]), len(r["visits"])
        full = r["costed_lines"] == r["lines"]
        r["contribution_known"] = r["covered_revenue"]-r["direct_cost_known"]
        r["contribution"] = r["contribution_known"] if full else None
        r["margin"] = r["contribution"]/r["revenue"] if full and r["revenue"] else None
        r["contribution_per_hour"] = (r["contribution"]*60/r["minutes_known"]
            if full and r["timed_costed_lines"] == r["lines"] and r["minutes_known"] > 0 else None)
        r["average_line"] = r["revenue"]/r["known_lines"] if r["known_lines"] else None
        services.append(r)
    total_revenue = sum((m["revenue"] for m in months.values()), ZERO)
    for m in months.values():
        m["patients"] = len(m.pop("active"))
        m["visit_days"] = len(m["visit_days"])
        day_amounts = list(m.pop("known_day_amounts").values())
        m["known_visit_days"] = len(day_amounts)
        m["average_day"] = sum(day_amounts, ZERO)/len(day_amounts) if day_amounts else None
        m["first_observed"] = len(m["first_observed"])
        m["revenue_per_calendar_day"] = m["revenue"]/m["days"]
        fraction = Decimal(m["days"])/monthrange(int(m["month"][:4]), int(m["month"][5:]))[1]
        m["fixed_cost"] = fixed_monthly*fraction if fixed_monthly is not None else None
        m["marketing_cost"] = marketing_monthly*fraction if marketing_monthly is not None else None
        full = m["costed_lines"] == m["revenue_lines"]
        # Missing amounts still make the month's operating result unavailable.
        month_unknown = any(line.amount is None for v in visits if v.day.strftime("%Y-%m") == m["month"] for line in v.services)
        m["contribution"] = m["contribution_known"] if full and not month_unknown else None
        m["operating_result"] = (m["contribution"]-m["fixed_cost"]-m["marketing_cost"]
            if m["contribution"] is not None and m["fixed_cost"] is not None and m["marketing_cost"] is not None else None)
        m["break_even_revenue"] = ((m["fixed_cost"]+m["marketing_cost"])/(m["contribution"]/m["revenue"])
            if m["revenue"] > 0 and m["contribution"] is not None and m["contribution"] > 0
            and m["fixed_cost"] is not None and m["marketing_cost"] is not None else None)
    complete = [m for m in months.values() if m["complete"]]
    mean_daily = sum((m["revenue_per_calendar_day"] for m in complete), ZERO)/len(complete) if complete else None
    for m in months.values():
        m["daily_index"] = m["revenue_per_calendar_day"]/mean_daily if m["complete"] and mean_daily else None
    concentration = sorted((p["revenue"] for p in patient_rows if p["revenue"] is not None), reverse=True)
    top_n = (len(concentration)+4)//5
    return {"empty": False, "start": start, "end": observation_end,
        "revenue": total_revenue, "patients": patient_rows, "patient_stats": _stats([p["revenue"] for p in patient_rows]),
        "services": sorted(services, key=lambda r: (-r["revenue"],r["service"])),
        "months": list(months.values()), "top20_share": sum(concentration[:top_n],ZERO)/total_revenue if total_revenue else None,
        "top20_n": top_n, "ltv_windows": cohort_windows(visits, observation_end),
        "retention": retention_cohorts(visits, observation_end),
        "cost_coverage": sum((r["covered_revenue"] for r in services),ZERO)/total_revenue if total_revenue else None,
        "all_costed": bool(services) and all(r["contribution"] is not None for r in services),
        "contribution_known": sum((r["contribution_known"] for r in services),ZERO)}


def cohort_windows(visits, observation_end, horizons=(30,90,180,365)):
    groups = group_visits([v for v in visits if v.day <= observation_end])
    cohorts = defaultdict(list)
    for patient, history in groups.items():
        named = [v for v in history if v.documented_services]
        if named:
            cohorts[named[0].day.strftime("%Y-%m")].append((named[0].day, history))
    result = []
    for cohort, members in sorted(cohorts.items()):
        for horizon in horizons:
            mature = [(first,h) for first,h in members if first+timedelta(days=horizon-1) <= observation_end]
            values, returned = [], 0
            for first, history in mature:
                window = [v for v in history if first <= v.day < first+timedelta(days=horizon)]
                amounts = [v.revenue for v in window if v.revenue is not None]
                values.append(sum(amounts,ZERO) if amounts else None)
                returned += any(v.day > first and v.documented_services for v in window)
            result.append({"cohort":cohort,"horizon":horizon,"cohort_size":len(members),
                **_stats(values),"returned":returned,"return_rate":returned/len(mature) if mature else None})
    return result


def retention_cohorts(visits, observation_end):
    groups = group_visits([v for v in visits if v.day <= observation_end])
    cohorts = defaultdict(list)
    for history in groups.values():
        days = {v.day for v in history if v.documented_services}
        if days:
            first = min(days).replace(day=1)
            cohorts[first].append({d.strftime("%Y-%m") for d in days})
    rows = []
    for cohort, active_months in sorted(cohorts.items()):
        row = {"cohort":cohort.strftime("%Y-%m"), "n":len(active_months)}
        for age in range(12):
            target = month_at(cohort,age)
            row[f"M{age}"] = (sum(target.strftime("%Y-%m") in active for active in active_months)/len(active_months)
                              if month_end(target) <= observation_end else None)
        rows.append(row)
    return rows


def scenario_ltv(average_visit, visits_per_year, annual_retention, years,
                 contribution_rate, discount_rate, acquisition_cost):
    values = [decimal(v) for v in (average_visit,visits_per_year,annual_retention,contribution_rate,discount_rate,acquisition_cost)]
    average_visit, visits_per_year, annual_retention, contribution_rate, discount_rate, acquisition_cost = values
    if any(v is None for v in values) or not isinstance(years,int) or not 1 <= years <= 20:
        raise ValueError("Заполните все параметры; горизонт от 1 до 20 лет")
    if min(average_visit,visits_per_year,acquisition_cost,discount_rate) < 0 or not 0 <= annual_retention <= 1 or not 0 <= contribution_rate <= 1:
        raise ValueError("Некорректные параметры сценария")
    rows = []
    for year in range(1,years+1):
        probability = Decimal(1) if year == 1 else annual_retention**(year-1)
        revenue = average_visit*visits_per_year*probability
        pv = revenue*contribution_rate/(1+discount_rate)**year
        rows.append({"year":year,"probability":probability,"revenue":revenue,"discounted_contribution":pv})
    return {"rows":rows,"revenue":sum((r["revenue"] for r in rows),ZERO),
        "contribution_pv":sum((r["discounted_contribution"] for r in rows),ZERO),
        "after_cac":sum((r["discounted_contribution"] for r in rows),ZERO)-acquisition_cost}
