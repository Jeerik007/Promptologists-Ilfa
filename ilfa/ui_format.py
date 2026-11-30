def day_label(value):
    return value.strftime("%d.%m.%Y")


def number(value, precision=0):
    return f"{value:,.{precision}f}".replace(",", " ").replace(".", ",")


def rub(value):
    return "Нет данных" if value is None else f"{number(value)} ₽"


def money(value):
    return float(value) if value is not None else None
