"""Fixed pilot cohorts and manually verified visit outcomes."""
from datetime import date, timedelta
from uuid import uuid4

from ilfa.analysis import PILOT_WINDOW
from ilfa.workflow import edit_workflow, patient_ref

ARMS = ("Контакт", "Контроль")
RESULTS = ("Не сверено", "Визит состоялся", "Визита не было")


def active_members(state, as_of):
    members = {
        ref: member
        for pilot in state.get("pilots", {}).values()
        if date.fromisoformat(pilot["start"]) <= as_of <= date.fromisoformat(pilot["end"])
        for ref, member in pilot["members"].items()
    }
    return members, {member["visit_id"]: member for member in members.values()}


def save_pilot(name, start, assigned, visit_ids, path):
    name = name.strip()
    if not name or len(name) > 80 or set(assigned.values()) != set(ARMS):
        raise ValueError("Укажите название и сформируйте обе группы")
    end = start + timedelta(days=PILOT_WINDOW)
    with edit_workflow(path) as state:
        pilots = state.setdefault("pilots", {})
        members = {patient_ref(patient): {"arm": arm, "visit_id": visit_ids[patient]} for patient, arm in assigned.items()}
        if any(p["name"].casefold() == name.casefold() for p in pilots.values()):
            raise ValueError("Пилот с таким названием уже существует")
        for previous in pilots.values():
            overlaps = previous["start"] <= end.isoformat() and previous["end"] >= start.isoformat()
            prior_visits = {member["visit_id"] for member in previous["members"].values()}
            if overlaps and (members.keys() & previous["members"].keys() or prior_visits.intersection(visit_ids.values())):
                raise ValueError("Участник уже включён в пилот с пересекающимся окном")
        pilots[uuid4().hex] = {"name": name, "start": start.isoformat(), "end": end.isoformat(),
                              "members": members, "results": {}}


def save_result(pilot_id, ref, result, checked_day, path):
    if result not in RESULTS[1:] or checked_day > date.today():
        raise ValueError("Укажите подтверждённый исход и прошедшую дату")
    with edit_workflow(path) as state:
        pilot = state.get("pilots", {}).get(pilot_id)
        if not pilot or ref not in pilot["members"]:
            raise ValueError("Участник отсутствует в зафиксированном распределении")
        start, end = date.fromisoformat(pilot["start"]), date.fromisoformat(pilot["end"])
        if result == RESULTS[1] and not start < checked_day <= end:
            raise ValueError("Повторный визит должен приходиться на окно после распределения")
        if result == RESULTS[2] and checked_day < end:
            raise ValueError("Отсутствие визита можно подтвердить по завершении окна")
        pilot["results"][ref] = {"outcome": result, "date": checked_day.isoformat()}


def summarize(pilot):
    totals = {arm: {"assigned": 0, "checked": 0, "returned": 0} for arm in ARMS}
    for ref, member in pilot["members"].items():
        stats = totals[member["arm"]]
        stats["assigned"] += 1
        if result := pilot["results"].get(ref):
            stats["checked"] += 1
            stats["returned"] += result["outcome"] == RESULTS[1]
    return totals
