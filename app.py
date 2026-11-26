from collections import Counter
from datetime import timedelta

import duckdb
import pandas as pd
import streamlit as st

from ilfa.analysis import PILOT_SEED, PILOT_WINDOW, RETURN_WINDOW, analyze, assign_pilot, project_effect
from ilfa.demo import DEMO_DATE, demo_visits
from ilfa.rules import (
    CALIBRATION_WINDOW, DEFAULT_IMPLANT_DAYS, DEFAULT_REVIEW_DAYS, IMPLANT, RETURN, REVIEW, RULES,
    calibration, contact_queue, group_visits,
)
from ilfa.storage import DB_PATH, read_visits


st.set_page_config(page_title="Ильфа · Возврат пациентов", page_icon="✚", layout="wide")

st.markdown("""
<style>
[data-testid="stMainBlockContainer"] { max-width: 1240px; padding-top: 2.1rem; }
[data-testid="stVerticalBlockBorderWrapper"] { border-color: #d6e7e2; }
[data-testid="stMetricLabel"] p { color: #365c5a; }
[data-testid="stSidebar"] { border-right: 1px solid #e0ebe8; }
.ilfa-brand { color: #11695b; font-size: .9rem; font-weight: 700; letter-spacing: .12em; }
</style>
""", unsafe_allow_html=True)


def day_label(value):
    return value.strftime("%d.%m.%Y")


def number(value, precision=0):
    return f"{value:,.{precision}f}".replace(",", " ").replace(".", ",")


def rub(value):
    return "Нет данных" if value is None else f"{number(value)} ₽"


def money(value):
    return float(value) if value is not None else None


def queue_view(queue, groups, aliases, return_days):
    if not queue:
        st.info("При текущих порогах очередь пуста. Можно изменить дату отбора или пороги.")
        return

    st.markdown("#### Очередь администратора")
    counts = Counter(c.action.rule for c in queue)
    st.caption(
        f"{len(queue)} пациентов в очереди · {counts[REVIEW]} на проверку · "
        f"{counts[IMPLANT]} на контроль после имплантации · {counts[RETURN]} после одного визита"
    )
    filter_rule = st.selectbox("Причина контакта", ("Все причины", *RULES))
    filtered = [c for c in queue if filter_rule in {"Все причины", c.action.rule}]
    if not filtered:
        st.info("По этому правилу пока нет пациентов.")
        return

    by_patient = {c.patient: c for c in filtered}
    patient = st.selectbox(
        "Пациент в очереди",
        list(by_patient),
        format_func=lambda key: f"{aliases[key]} · {by_patient[key].action.rule} · "
        f"{by_patient[key].action.days} дн.",
    )
    candidate = by_patient[patient]
    signal = candidate.action
    details, draft = st.columns([1, 1], gap="large")
    with details.container(border=True):
        st.caption(aliases[patient])
        st.subheader(signal.rule)
        st.write(signal.reason)
        st.markdown(f"**Карточка № {signal.visit.id} · {day_label(signal.visit.day)}**")
        st.write(signal.service)
        st.caption(candidate.priority_note)
        if candidate.other:
            st.caption("Другие основания: " + ", ".join(s.rule.lower() for s in candidate.other) + ".")
        if signal.rule == IMPLANT:
            st.caption("Правило также требует, чтобы с последней карточки прошло не менее 30 дней.")
        with st.expander("Открыть историю визитов"):
            for visit in reversed(groups[patient]):
                st.markdown(f"**{day_label(visit.day)} · визит № {visit.id}**")
                if not visit.documented_services:
                    st.caption("Названия услуг отсутствуют")
                if visit.services:
                    st.dataframe(pd.DataFrame([{
                        "Услуга": row.name or "Название отсутствует",
                        "Сумма, ₽": money(row.amount),
                    } for row in visit.services]), hide_index=True, width="stretch")
    with draft.container(border=True):
        review = signal.rule == REVIEW
        st.subheader("Проверка сотрудником" if review else "Черновик сообщения")
        st.caption("Сначала проверьте план лечения в системе клиники." if review else
                   "Проверьте уместность контакта и отредактируйте текст перед использованием.")
        st.text_area("Заметка для сотрудника" if review else "Текст сообщения", value=signal.message,
                     height=170, key=f"draft-{signal.rule}-{signal.visit.id}")
    st.caption(f"Порог возврата в настройках: {return_days} дн. Порядок действий: проверка, контроль, возврат.")


def analytics_view(visits, groups, aliases, metrics, observation_end, gaps, eligible, calibrated,
                   regular_min, high_threshold):
    start = min(v.day for v in visits)
    pct = 100 * metrics["followup_returned"] / metrics["followup_eligible"] if metrics["followup_eligible"] else None
    st.subheader("Визиты, возврат и выручка")
    st.caption(f"Доступный период · {day_label(start)} — {day_label(observation_end)}")
    cols = st.columns(4)
    cols[0].metric("Пациенты", number(len(groups)))
    cols[1].metric("Карточки визитов", number(len(visits)))
    cols[2].metric("Возврат за 90 дней", "Нет базы" if pct is None else f"{number(pct, 1)} %")
    cols[3].metric("Выручка по выгрузке", rub(metrics["total_revenue"]))
    st.caption(f"Возврат · {metrics['followup_returned']} из {metrics['followup_eligible']} пациентов "
               "с 90 днями наблюдения после первой карточки с указанной услугой. "
               "Повтором считается следующий отдельный день с указанной услугой.")
    st.caption(f"{number(metrics['empty_cards'])} карточек без названий услуг. "
               "Они входят в число карточек и исключаются из метрики возврата. "
               f"Сумм по строкам без названия: {metrics['unnamed_amounts']}.")

    monthly = pd.DataFrame.from_dict(metrics["months"], orient="index").rename(columns={
        "revenue": "Выручка, ₽", "cards": "Все карточки", "with_services": "Карточки с услугами",
    })
    monthly["Выручка, ₽"] = monthly["Выручка, ₽"].astype(float)
    monthly.index.name = "Месяц"
    left, right = st.columns(2, gap="large")
    with left:
        st.markdown("#### Месячная выручка")
        st.bar_chart(monthly["Выручка, ₽"], color="#11695B")
    with right:
        st.markdown("#### Месячная динамика визитов")
        st.line_chart(monthly[["Все карточки", "Карточки с услугами"]], color=["#132E32", "#169785"])
    with st.expander("Таблица месячных показателей"):
        st.dataframe(monthly, width="stretch")
    st.caption("Выручка — сумма поля «Сумма» по строкам. Для проверки повторяемости сезонности нужны дополнительные годы.")

    st.markdown("#### Сегменты и накопленная выручка")
    st.dataframe(pd.DataFrame([
        {"Сегмент": r, "Пациенты": metrics["queue"][r]} for r in RULES
    ] + [{"Сегмент": "Постоянные с высокими тратами", "Пациенты": metrics["regular"]}]),
        hide_index=True, width="stretch")
    st.caption(f"Очередь учитывает только приоритетное правило. Постоянные могут входить в очередь. "
               f"Порог постоянных · {regular_min} разных дня с услугами и от {rub(high_threshold)} за доступный период.")
    st.metric("Средняя накопленная выручка на пациента за период", rub(metrics["avg_patient_revenue"]))
    st.caption(f"Сумма известных начислений на пациента. В среднее входят пациенты с хотя бы одной "
               f"известной суммой ({metrics['known_patient_revenue']} из {len(groups)}).")
    with st.expander("Выручка по пациентам и услугам"):
        st.dataframe(pd.DataFrame([{
            "Пациент": aliases[k], "Дни с услугами": v["visit_days"],
            "Накопленная выручка, ₽": money(v["revenue"]),
        } for k, v in metrics["patients"].items()]).sort_values("Накопленная выручка, ₽", ascending=False),
            width="stretch", hide_index=True)
        st.dataframe(pd.DataFrame([{
            "Услуга": k, "Строк": v["rows"], "С указанной суммой": v["known"],
            "Выручка, ₽": money(v["revenue"]) if v["known"] else None,
        } for k, v in metrics["services"].items()],
            columns=["Услуга", "Строк", "С указанной суммой", "Выручка, ₽"]),
            width="stretch", hide_index=True)
        st.caption("Для маржи по услугам нужны прямые затраты на материалы, лабораторию и работу врачей по каждой услуге.")

    st.markdown("#### Интервал до первого повторного визита")
    st.caption(f"Окно {CALIBRATION_WINDOW} дней полностью наблюдалось у {eligible} пациентов. "
               f"За это окно вернулись {len(gaps)}. Рекомендация — эмпирический 80-й процентиль по вернувшимся.")
    if gaps:
        bins = [0, 7, 14, 30, 60, 90, 120, 150, 180]
        histogram = pd.cut(gaps, bins, labels=[f"{a + 1}–{b}" for a, b in zip(bins, bins[1:])])
        bucket_counts = pd.Series(histogram).value_counts(sort=False).rename("Пациенты")
        bucket_counts.index = bucket_counts.index.astype(str)
        st.bar_chart(bucket_counts, color="#169785", sort=False)
        st.caption(f"Порог по данным · {calibrated} дн. Это начальная настройка для проверки в пилоте.")
    else:
        st.caption("Данных для оценки пока мало. В настройках используется стартовое значение 90 дней.")


def pilot_view(queue, groups, aliases, metrics, as_of):
    st.subheader("Пилот с контрольной группой")
    st.write("Сравните долю пациентов с состоявшимся повторным визитом за 60 дней после распределения. "
             "Считайте по исходным группам, даже если сотрудник не смог связаться с пациентом.")
    st.caption("При включении сотрудник сверяет актуальные записи и возможность контакта в системе клиники. "
               "Сначала зафиксируйте состав групп. Контроль получает обычное обслуживание. "
               "Визиты сверяйте с клинической системой после закрытия окна.")
    filter_rule = st.selectbox("Сегмент для пилота", ("Оба контактных сценария", RETURN, IMPLANT))
    candidates = [c for c in queue if c.action.rule != REVIEW and
                  filter_rule in {"Оба контактных сценария", c.action.rule}]
    excluded = st.multiselect("Исключить после сверки", [c.patient for c in candidates],
                              format_func=aliases.__getitem__)
    assigned = assign_pilot([c for c in candidates if c.patient not in excluded])
    counts = Counter(assigned.values())
    dates = (day_label(as_of), day_label(as_of + timedelta(days=PILOT_WINDOW)))
    cols = st.columns(3)
    cols[0].metric("В выборке пилота", len(assigned))
    cols[1].metric("Группа контакта", counts["Контакт"])
    cols[2].metric("Группа контроля", counts["Контроль"])
    st.caption(f"Черновое распределение 1:1 по пациентам с фиксированным seed {PILOT_SEED}. "
               f"Пример окна наблюдения · {dates[0]} — {dates[1]}.")
    if len(assigned) >= 2:
        table = pd.DataFrame([{
            "Пациент": aliases[p], "Номер визита для сверки": groups[p][0].id,
            "Группа": group, "Дата распределения": dates[0], "Наблюдать до": dates[1],
        } for p, group in assigned.items()])
        st.download_button("Скачать черновое распределение (CSV)", table.to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"ilfa-pilot-{as_of}.csv", mime="text/csv")
    else:
        st.info("Для разделения на две группы нужно хотя бы два пациента. Размер пилота зависит от ожидаемого эффекта.")

    st.markdown("#### Экономика трёх сценариев")
    a, b, c = st.columns(3)
    check_value = round(metrics["avg_check"]) if metrics["avg_check"] is not None else 0
    average_check = a.number_input("Средний чек повторного визита, ₽", min_value=0, value=check_value, step=100)
    margin = b.number_input("Маржа, %", min_value=0, max_value=100, value=45, step=5)
    cost = c.number_input("Стоимость контакта на пациента, ₽", min_value=0, value=60, step=10)
    st.caption(f"Чек по умолчанию · средняя сумма {metrics['known_checks']} карточек с услугами и известными "
               "суммами после первого дня с услугой. Маржа, стоимость контакта и прирост конверсии — допущения.")
    rows = []
    for label, delta in [("Осторожный", 2), ("Базовый", 5), ("Сильный", 8)]:
        extra_visits, revenue, spend, net = project_effect(
            counts["Контакт"], average_check, margin / 100, cost, delta / 100
        )
        rows.append({
            "Сценарий": label, "Прирост, п.п.": delta, "Доп. визиты": round(extra_visits, 1),
            "Доп. выручка, ₽": round(revenue), "Расходы, ₽": round(spend), "Эффект после расходов, ₽": round(net),
        })
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    if average_check * margin:
        threshold = 100 * cost / (average_check * margin / 100)
        st.caption(f"Безубыточность по текущим допущениям · прирост {number(threshold, 2)} п.п.")
    st.caption("Доп. выручка = прирост доли × группа контакта × чек. "
               "Эффект = доп. выручка × маржа − стоимость контактов. "
               "В пилоте измеряются прирост, чек повторных визитов и фактическая стоимость контакта. "
               "Маржу клиника уточняет по своим затратам.")


st.markdown('<div class="ilfa-brand">ИЛЬФА</div>', unsafe_allow_html=True)
st.title("С кем связаться сегодня?")

has_database = DB_PATH.is_file()
data_options = ("Выгрузка клиники", "Демо") if has_database else ("Демо",)
with st.sidebar:
    st.header("Параметры отбора")
    source = st.radio("Данные", data_options, horizontal=has_database)
demo = source == "Демо"
if demo:
    all_visits = demo_visits()
else:
    try:
        all_visits = read_visits(DB_PATH)
    except (OSError, duckdb.Error) as exc:
        st.error(f"Не удалось прочитать базу: {exc}")
        st.stop()

if not all_visits:
    st.info("Загрузите карточки визитов по инструкции в README.")
    st.stop()

first_day, last_day = min(v.day for v in all_visits), max(v.day for v in all_visits)
with st.sidebar:
    as_of = st.date_input("Дата отбора", DEMO_DATE if demo else last_day, min_value=first_day,
                          max_value=max(last_day, DEMO_DATE) + timedelta(days=730), key=f"date-{source}",
                          format="DD.MM.YYYY")
visits = [v for v in all_visits if v.day <= as_of]
groups = group_visits(visits)
observation_end = min(as_of, DEMO_DATE if demo else last_day)
calibrated, gaps, eligible = calibration(groups, observation_end)
aliases = {key: f"Пациент {history[0].id:06d}" for key, history in group_visits(all_visits).items()}
with st.sidebar:
    return_days = st.number_input("Срок после единственного визита, дн.", 1, 730, calibrated,
                                  key=f"return-{source}-{calibrated}")
    st.caption(f"По текущей выборке · {calibrated} дн." if gaps else "Стартовое значение · 90 дн.")
    implant_days = st.number_input("Срок после установки имплантата, дн.", 1, 730, DEFAULT_IMPLANT_DAYS)
    st.caption("Срок согласует клиника. Начальная настройка взята из кейса.")
    review_days = st.number_input("Срок до сверки этапа лечения, дн.", 1, 730, DEFAULT_REVIEW_DAYS)
    with st.expander("Постоянные пациенты"):
        regular_min = st.number_input("Минимум дней с услугами", 2, 100, 3)
        high_threshold = st.number_input("Минимум расходов пациента, ₽", min_value=0, value=50_000, step=5_000)
    st.divider()
    st.caption("Импорт новых .xls выполняется локально через команду из README.")

queue = contact_queue(groups, as_of, return_days, implant_days, review_days)
metrics = analyze(visits, groups, observation_end, queue, regular_min, high_threshold)
st.caption(f"{'Учебные карточки' if demo else 'Выгрузка клиники'} · отбор на {day_label(as_of)} · "
           f"данные до {day_label(observation_end)}")
if demo and not has_database:
    st.caption("Для анализа выгрузки клиники загрузите исходный Excel по инструкции в README.")

page = st.segmented_control("Раздел", ("Очередь", "Аналитика", "Пилот"), default="Очередь", label_visibility="collapsed")
if page == "Аналитика":
    analytics_view(visits, groups, aliases, metrics, observation_end, gaps, eligible, calibrated,
                   regular_min, high_threshold)
elif page == "Пилот":
    pilot_view(queue, groups, aliases, metrics, as_of)
else:
    queue_view(queue, groups, aliases, return_days)
