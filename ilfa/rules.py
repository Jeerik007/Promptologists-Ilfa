import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from math import ceil

from ilfa.model import Visit


RETURN = "Вернуть после одного визита"
IMPLANT = "Предложить контроль после имплантации"
REVIEW = "Проверить этап лечения"
RULES = (REVIEW, IMPLANT, RETURN)
DEFAULT_IMPLANT_DAYS = 365
DEFAULT_REVIEW_DAYS = 30
CALIBRATION_WINDOW = 180
INSTALL = re.compile(r"^установка\s+имплантата(?:\b|$)", re.IGNORECASE)
REMOVAL = re.compile(r"^удаление\s+имплантата(?:\b|$)", re.IGNORECASE)
TEMPORARY = re.compile(
    r"^временная\s+(?:пломба|коронка)\b|^изготовление\s+временной\s+коронки\b"
    r"|^(?:первичное\s+эндодонтическое\s+лечение|перелечивание).*\b1\s*[-–]?\s*й\s+этап\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Signal:
    rule: str
    threshold: int
    visit: Visit
    service: str | None
    days: int
    message: str

    @property
    def reason(self):
        base = f"{self.days} дн. с визита при пороге {self.threshold} дн."
        descriptions = {
            REVIEW: "В последнем визите с услугами есть временная работа или первый этап.",
            IMPLANT: "В карточке есть явно записанная установка имплантата.",
            RETURN: "В выгрузке есть одна карточка с указанной услугой и без более поздних карточек.",
        }
        return f"{descriptions[self.rule]} {base}"


@dataclass(frozen=True)
class Candidate:
    patient: str
    action: Signal
    other: tuple[Signal, ...]

    @property
    def priority_note(self):
        if not self.other:
            return "Сработало одно правило."
        if self.action.rule == REVIEW:
            return "Сначала сотрудник сверяет статус лечения. Затем он решает, уместно ли приглашение."
        return "Контроль по конкретной услуге имеет приоритет перед общим приглашением."


def group_visits(visits: list[Visit]) -> dict[str, list[Visit]]:
    groups = defaultdict(list)
    for visit in sorted(visits, key=lambda v: (v.day, v.id)):
        groups[visit.patient].append(visit)
    return dict(groups)


def documented(visits: list[Visit]) -> list[Visit]:
    return [v for v in visits if v.documented_services]


def first_return_time(visits: list[Visit]) -> int | None:
    if not visits:
        return None
    first = visits[0].day
    return next(((v.day - first).days for v in visits if v.day > first), None)


def calibration(groups: dict[str, list[Visit]], observation_end: date) -> tuple[int, list[int], int]:
    gaps = []
    eligible = 0
    for history in groups.values():
        visits = documented(history)
        if not visits or visits[0].day > observation_end - timedelta(days=CALIBRATION_WINDOW):
            continue
        eligible += 1
        gap = first_return_time(visits)
        if gap is not None and gap <= CALIBRATION_WINDOW:
            gaps.append(gap)
    gaps.sort()
    return (gaps[ceil(.8 * len(gaps)) - 1] if gaps else 90), gaps, eligible


def latest_match(visits: list[Visit], pattern):
    for visit in reversed(visits):
        for name in visit.documented_services:
            if pattern.search(name):
                return visit, name
    return None


def contact_queue(
    groups: dict[str, list[Visit]], as_of: date, return_days: int,
    implant_days: int = DEFAULT_IMPLANT_DAYS, review_days: int = DEFAULT_REVIEW_DAYS,
) -> list[Candidate]:
    candidates = []
    for patient, history in groups.items():
        signals = []
        visits = documented(history)
        if not visits:
            continue
        last = visits[-1]
        elapsed = (as_of - last.day).days
        match = latest_match([last], TEMPORARY)
        if match and elapsed >= review_days:
            signals.append(Signal(REVIEW, review_days, last, match[1], elapsed,
                "Сверьте план и статус лечения в клинической системе. Уточните, нужна ли связь с пациентом."))
        implant = latest_match(visits, INSTALL)
        removal = latest_match(visits, REMOVAL)
        if implant:
            visit, name = implant
            since = (as_of - visit.day).days
            last_visit_since = (as_of - history[-1].day).days
            still_valid = removal is None or (removal[0].day, removal[0].id) < (visit.day, visit.id)
            if still_valid and since >= implant_days and last_visit_since >= 30:
                signals.append(Signal(IMPLANT, implant_days, visit, name, since,
                    "Здравствуйте! Это клиника «Ильфа». Хотим предложить плановый контрольный визит. "
                    "Если вам удобно, подберём время."))
        if len(history) == 1 and elapsed >= return_days:
            signals.append(Signal(RETURN, return_days, last, last.documented_services[0], elapsed,
                "Здравствуйте! Это клиника «Ильфа». Вы были у нас на приёме. "
                "Если хотите записаться на повторный визит, мы поможем подобрать удобное время."))
        if signals:
            candidates.append(Candidate(patient, signals[0], tuple(signals[1:])))
    return sorted(candidates, key=lambda c: (RULES.index(c.action.rule), -c.action.days, c.action.visit.id))
