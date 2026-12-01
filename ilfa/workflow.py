"""Local operator decisions. Never interpret a generation as a sent message."""
import hashlib
import json
import os
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock

from ilfa.rules import INTERNAL_RULES

DEFAULT_PATH = Path(os.getenv("ILFA_WORKFLOW",Path(__file__).resolve().parents[1]/"data"/"workflow.json"))
STATUSES = ("Не проверено", "Можно связаться", "Уже записан", "Отказ от контакта", "Пауза")
CONTACT_OUTCOMES = {
    "Не удалось связаться": None,
    "Связались": "Можно связаться",
    "Записан после контакта": "Уже записан",
    "Попросил перезвонить": "Можно связаться",
    "Отказался от контактов": "Отказ от контакта",
}
_write_lock = RLock()


def patient_ref(patient):
    return hashlib.sha256(patient.encode("utf-8")).hexdigest()


def load_state(path=DEFAULT_PATH):
    if not path.exists():
        return {"patients":{},"drafts":[]}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data,dict) or not isinstance(data.get("patients"),dict) or not isinstance(data.get("drafts"),list):
            raise ValueError("Некорректная структура")
        if any(not isinstance(record,dict) or record.get("status") not in STATUSES
               for record in data["patients"].values()) or any(not isinstance(d,dict) for d in data["drafts"]):
            raise ValueError("Некорректные записи журнала")
        return data
    except (OSError,ValueError) as exc:
        raise ValueError("Не удалось прочитать журнал. Проверьте файл workflow.json; существующие решения сохранены.") from exc


def save_state(state, path=DEFAULT_PATH):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,delete=False,suffix=".tmp") as stream:
            temporary = Path(stream.name)
            json.dump(state,stream,ensure_ascii=False,indent=2,default=str)
        os.replace(temporary,path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def blocked_reason(record, as_of: date, cooldown=30):
    if record.get("status") in STATUSES[2:]:
        return record["status"]
    if record.get("next_action"):
        try:
            next_action = date.fromisoformat(record["next_action"])
        except (ValueError,TypeError):
            return "Проверьте дату следующего действия"
        if next_action > as_of:
            return f"Следующее действие {next_action:%d.%m.%Y}"
        if record.get("outcome") in {"Попросил перезвонить", "Не удалось связаться", "Связались"}:
            return ""
    last_activity = record.get("attempted_on") or record.get("contacted_on")
    if last_activity:
        try:
            last = date.fromisoformat(last_activity)
        except (ValueError, TypeError):
            return "Проверьте дату последнего контакта"
        if (as_of-last).days < cooldown:
            return f"Пауза после попытки контакта · {cooldown} дн."
    return ""


@contextmanager
def edit_workflow(path):
    with _write_lock:
        state = load_state(path)
        yield state
        save_state(state, path)


def contact_record(state, patient, history):
    records = state["patients"]
    current = records.get(patient_ref(patient))
    if current is not None:
        return current
    # Carry restrictive legacy decisions forward until the identified record is reviewed.
    if history[0].patient_id:
        legacy = [records.get(patient_ref(visit.patient), {}) for visit in history]
        for status in ("Отказ от контакта", "Уже записан", "Пауза"):
            if any(record.get("status") == status for record in legacy):
                return {"status": status}
        dates = [record.get("attempted_on") or record.get("contacted_on") for record in legacy]
        latest = max((day for day in dates if day), default=None)
        if latest:
            return {"status": STATUSES[0], "attempted_on": latest}
    return {}


def save_patient(patient, status, contacted_on=None, path=DEFAULT_PATH):
    if status not in STATUSES:
        raise ValueError("Неизвестный статус")
    with edit_workflow(path) as state:
        record = state["patients"].setdefault(patient_ref(patient), {})
        record["status"] = status
        if contacted_on is not None:
            record["contacted_on"] = contacted_on.isoformat()


def record_contact(patient, day, outcome, channel, owner, next_action, *, cooldown, path=DEFAULT_PATH):
    if outcome not in CONTACT_OUTCOMES:
        raise ValueError("Выберите исход контакта")
    if day > date.today():
        raise ValueError("Дата контакта не может быть позже сегодняшней")
    owner = owner.strip()
    if not owner or len(owner) > 80:
        raise ValueError("Укажите ответственного, до 80 символов")
    if (outcome == "Попросил перезвонить" and next_action is None) or (next_action and next_action <= day):
        raise ValueError("Дата следующего действия должна быть позже даты контакта")
    ref = patient_ref(patient)
    with edit_workflow(path) as state:
        record = state["patients"].get(ref, {})
        latest = record.get("attempted_on") or record.get("contacted_on")
        if latest and day.isoformat() < latest:
            raise ValueError("Дата контакта раньше предыдущей попытки")
        if record.get("status") != "Можно связаться" or blocked_reason(record, day, cooldown):
            raise ValueError("Сначала проверьте статус и паузу на дату контакта")
        item = {"date": day.isoformat(), "outcome": outcome, "channel": channel, "owner": owner,
                "next_action": next_action.isoformat() if next_action else None}
        history = state.setdefault("contacts", {}).setdefault(ref, [])
        if item in history:
            raise ValueError("Такой результат уже записан")
        history.append(item)
        record.update({"outcome": outcome, "owner": owner, "next_action": item["next_action"],
                       "attempted_on": item["date"]})
        if status := CONTACT_OUTCOMES[outcome]:
            record.update({"status": status, "contacted_on": item["date"]})


def confirm_review(patient, visit_id, outcome, note, as_of, path=DEFAULT_PATH, *, rule=None):
    if outcome not in {"Этап завершён", "Приглашение уместно"}:
        raise ValueError("Укажите результат сверки")
    with edit_workflow(path) as state:
        ref = patient_ref(patient)
        reviews = state.setdefault("reviews", {}).setdefault(ref, {})
        reviews[str(visit_id)] = {
            "outcome": outcome, "note": note.strip(), "date": as_of.isoformat(), "rule": rule,
            "contact_count": len(state.get("contacts", {}).get(ref, ())),
        }


def review_decisions(state, patient, visits, as_of):
    """Return closed reviews and invitations still pending a contact attempt."""
    ref = patient_ref(patient)
    closed, approved = set(), {}
    if not visits:
        return closed, approved
    cutoff = as_of.isoformat()
    latest = max(visit.day for visit in visits).isoformat()
    contacts = state.get("contacts", {}).get(ref, ())
    reviews = state.get("reviews", {}).get(ref, {})
    for visit in visits:
        review = reviews.get(str(visit.id))
        if not review or review["date"] > cutoff:
            continue
        closed.add(visit.id)
        if review["outcome"] != "Приглашение уместно" or review["date"] < latest:
            continue
        count = review.get("contact_count")
        later = contacts[count:] if isinstance(count, int) else [
            item for item in contacts if item["date"] >= review["date"]
        ]
        later = [item for item in later if item["date"] <= cutoff]
        if later:
            attempt = later[-1]
            if attempt["outcome"] not in {"Попросил перезвонить", "Не удалось связаться"} or not attempt.get("next_action"):
                continue
        rule = review.get("rule")
        approved[visit.id] = rule if rule in INTERNAL_RULES else None
    return closed, approved


def save_draft(patient, rule, text, provider, model, channel, prompt_version, path=DEFAULT_PATH):
    if not text.strip() or len(text)>5000:
        raise ValueError("Пустой или слишком длинный черновик")
    with edit_workflow(path) as state:
        state["drafts"].append({"patient_ref":patient_ref(patient),"rule":rule,"text":text,
            "provider":provider,"model":model,"channel":channel,"prompt_version":prompt_version,
            "saved_at":datetime.now(timezone.utc).isoformat()})
