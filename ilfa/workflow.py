"""Local operator decisions. Never interpret a generation as a sent message."""
import hashlib
import json
import os
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

DEFAULT_PATH = Path(os.getenv("ILFA_WORKFLOW",Path(__file__).resolve().parents[1]/"data"/"workflow.json"))
STATUSES = ("Не проверено", "Можно связаться", "Уже записан", "Отказ от контакта", "Пауза")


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
    if record.get("contacted_on"):
        try:
            last = date.fromisoformat(record["contacted_on"])
        except (ValueError,TypeError):
            return "Проверьте дату последнего контакта"
        if (as_of-last).days < cooldown:
            return f"Контакт был менее {cooldown} дней назад или позже даты отбора"
    return ""


def save_patient(patient, status, contacted_on=None, path=DEFAULT_PATH):
    if status not in STATUSES:
        raise ValueError("Неизвестный статус")
    state=load_state(path)
    record=state["patients"].setdefault(patient_ref(patient),{})
    record["status"]=status
    if contacted_on is not None:
        record["contacted_on"]=contacted_on.isoformat()
    save_state(state,path)


def save_draft(patient, rule, text, provider, model, channel, prompt_version, path=DEFAULT_PATH):
    if not text.strip() or len(text)>5000:
        raise ValueError("Пустой или слишком длинный черновик")
    state=load_state(path)
    state["drafts"].append({"patient_ref":patient_ref(patient),"rule":rule,"text":text,
        "provider":provider,"model":model,"channel":channel,"prompt_version":prompt_version,
        "saved_at":datetime.now(timezone.utc).isoformat()})
    save_state(state,path)
