import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from math import ceil

from ilfa.model import Visit
from ilfa.catalog import HYGIENE_PATTERN, ORTHO_PATTERN


RETURN = "Вернуть после одного визита"
IMPLANT = "Предложить контроль после имплантации"
REVIEW = "Проверить этап лечения"
HISTORY_REVIEW = "Сверить более ранний этап лечения"
ORTHO = "Сверить плановый ортодонтический визит"
HYGIENE = "Предложить повторный визит после гигиены"
REGULAR = "Вернуть ранее постоянного пациента"
RULES = (REVIEW, HISTORY_REVIEW, IMPLANT, ORTHO, HYGIENE, REGULAR, RETURN)
INTERNAL_RULES = (REVIEW, HISTORY_REVIEW)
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
            HISTORY_REVIEW: "В истории есть временная работа или первый этап; последующие визиты не подтверждают его завершение.",
            ORTHO: "В истории есть явно записанная плановая ортодонтическая коррекция. Срок — настройка для сверки.",
            HYGIENE: "В истории есть профессиональная гигиена. Повторный визит требует сверки с планом клиники.",
            REGULAR: "Достигнут минимум дней с услугами; после последней карточки был длительный перерыв.",
        }
        return f"{descriptions[self.rule]} {base}"


@dataclass(frozen=True)
class Candidate:
    patient: str
    action: Signal
    other: tuple[Signal, ...]
    invitation_approved: bool = False

    @property
    def needs_review(self):
        return self.action.rule in INTERNAL_RULES and not self.invitation_approved

    @property
    def priority_note(self):
        if self.invitation_approved:
            return "Сотрудник подтвердил приглашение по этому визиту."
        if not self.other:
            return "Сработало одно правило."
        if self.action.rule in INTERNAL_RULES:
            return "Сначала сотрудник сверяет статус лечения. Затем он решает, уместно ли приглашение."
        return "Контроль по конкретной услуге имеет приоритет перед общим приглашением."


def group_visits(visits: list[Visit]) -> dict[str, list[Visit]]:
    groups = defaultdict(list)
    for visit in sorted(visits, key=lambda v: (v.day, v.id)):
        groups[visit.group_key].append(visit)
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
    *, hygiene_days: int = 180, ortho_days: int = 60, regular_days: int = 180,
    history_review: bool = False, recent_days: int = 30, closed_reviews=None,
    regular_min: int = 3, callbacks=None, approved_reviews=None,
) -> list[Candidate]:
    if min(return_days, implant_days, review_days, hygiene_days, ortho_days, regular_days, recent_days) < 1:
        raise ValueError("Интервалы должны быть положительными")
    candidates = []
    closed_reviews = closed_reviews or {}
    approved_reviews = approved_reviews or {}
    callbacks = callbacks or set()
    for patient, history in groups.items():
        history = sorted((v for v in history if v.day <= as_of), key=lambda v: (v.day, v.id))
        signals = []
        visits = documented(history)
        if not visits:
            continue
        last = visits[-1]
        elapsed = (as_of - last.day).days
        open_visits = [visit for visit in visits if visit.id not in closed_reviews.get(patient, ())]
        match = latest_match([visit for visit in open_visits if visit.day == last.day], TEMPORARY)
        if match and elapsed >= review_days:
            signals.append(Signal(REVIEW, review_days, match[0], match[1], elapsed,
                "Сверьте план и статус лечения в клинической системе. Уточните, нужна ли связь с пациентом."))
        earlier = latest_match([visit for visit in open_visits if visit.day < last.day], TEMPORARY) if history_review and not match else None
        if history_review and not match and earlier and (as_of - earlier[0].day).days >= review_days:
            signals.append(Signal(HISTORY_REVIEW, review_days, earlier[0], earlier[1],
                (as_of - earlier[0].day).days,
                "Сверьте завершённость более раннего этапа по зубу и плану лечения. Более поздний визит мог быть по другой причине."))
        invitation = None
        approvals = approved_reviews.get(patient, {})
        approved = latest_match([visit for visit in visits if visit.id in approvals], TEMPORARY)
        if approved:
            visit, name = approved
            newest_pending = signals[0].visit if signals else None
            if newest_pending is None or (visit.day, visit.id) >= (newest_pending.day, newest_pending.id):
                rule = approvals[visit.id] or (REVIEW if visit.day == last.day else HISTORY_REVIEW)
                invitation = Signal(rule, review_days, visit, name, (as_of - visit.day).days, "")
        implant = latest_match(visits, INSTALL)
        removal = latest_match(visits, REMOVAL)
        if implant:
            visit, name = implant
            since = (as_of - visit.day).days
            last_visit_since = (as_of - history[-1].day).days
            still_valid = removal is None or (removal[0].day, removal[0].id) < (visit.day, visit.id)
            if still_valid and since >= implant_days and last_visit_since >= recent_days:
                signals.append(Signal(IMPLANT, implant_days, visit, name, since,
                    "Здравствуйте! Это клиника «Ильфа». Хотим предложить плановый контрольный визит. "
                    "Если вам удобно, подберём время."))
        last_card_elapsed = (as_of - history[-1].day).days
        for pattern, rule, threshold in ((ORTHO_PATTERN, ORTHO, ortho_days),
                                         (HYGIENE_PATTERN, HYGIENE, hygiene_days)):
            found = latest_match(visits, pattern)
            if found and (as_of - found[0].day).days >= threshold and last_card_elapsed >= recent_days:
                signals.append(Signal(rule, threshold, found[0], found[1], (as_of - found[0].day).days,
                    "Здравствуйте! Это клиника «Ильфа». Предлагаем согласовать повторный визит. Подобрать удобное время?"))
        if len({v.day for v in visits}) >= regular_min and last_card_elapsed >= regular_days:
            signals.append(Signal(REGULAR, regular_days, last, None, last_card_elapsed,
                "Здравствуйте! Это клиника «Ильфа». Если вы планируете новый визит, поможем подобрать удобное время. Связаться с вами для записи?"))
        if len(history) == 1 and elapsed >= return_days and last_card_elapsed >= recent_days:
            signals.append(Signal(RETURN, return_days, last, last.documented_services[0], elapsed,
                "Здравствуйте! Это клиника «Ильфа». Вы были у нас на приёме. "
                "Если хотите записаться на повторный визит, мы поможем подобрать удобное время."))
        if invitation:
            candidates.append(Candidate(patient, invitation, tuple(signals), invitation_approved=True))
        elif signals:
            candidates.append(Candidate(patient, signals[0], tuple(signals[1:])))
    return sorted(candidates, key=lambda c: (not c.needs_review,
        c.patient not in callbacks, RULES.index(c.action.rule), -(c.action.days - c.action.threshold), c.action.visit.id))
