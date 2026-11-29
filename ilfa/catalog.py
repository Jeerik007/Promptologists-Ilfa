"""Small, explicit service taxonomy. Source names are always preserved."""
import re

HYGIENE_PATTERN = re.compile(r"^профессиональная\s+гигиена", re.I)
ORTHO_PATTERN = re.compile(r"^ортодонтическая\s+коррекция\s*\(плановое\s+посещение\)", re.I)
CHILD_PATTERN = re.compile(r"детск|молочн|сменный.*прикус|временный.*прикус", re.I)


def category(name: str | None) -> str:
    value = (name or "").casefold().replace("ё", "е")
    if not value:
        return "Без названия"
    if HYGIENE_PATTERN.search(value):
        return "Гигиена"
    if re.search(r"анестез|cofferdam|кофер|optragate|изоляци", value):
        return "Сопутствующие услуги"
    if re.search(r"имплант|абатмент|формировател", value):
        return "Имплантация и протезирование на имплантатах"
    if re.search(r"ортодонт|брекет|элайнер|ретейнер", value):
        return "Ортодонтия"
    if re.search(r"томограф|рентген|сканирован|диагностик|снимок", value):
        return "Диагностика"
    if re.search(r"осмотр|консультац|прием|приём", value):
        return "Приёмы и консультации"
    if re.search(r"коронк|протез|винир|реставрац", value):
        return "Ортопедия и реставрации"
    if re.search(r"кариес|эндодонт|канал|пломб|пульп", value):
        return "Терапия"
    if re.search(r"удалени|резекци|пластик|хирург", value):
        return "Хирургия"
    return "Прочее — требуется разметка"
