from datetime import date, timedelta
from html import escape
from pathlib import Path

import duckdb
import pandas as pd
import streamlit as st

from ilfa.analysis import analyze
from ilfa.demo import DEMO_DATE, demo_visits
from ilfa.importer import read_uploaded_visits, read_xls_batch
from ilfa.pilot import active_members
from ilfa.rules import (
    CALIBRATION_WINDOW, DEFAULT_IMPLANT_DAYS, DEFAULT_REVIEW_DAYS, RULES,
    calibration, contact_queue, group_visits,
)
from ilfa.storage import DB_PATH, import_visits, read_visits
from ilfa.ui_format import day_label, money, number, rub
from ilfa.views_economics import economy_view
from ilfa.views_pilot import pilot_view
from ilfa.views_queue import queue_view
from ilfa.generation import patient_name
from ilfa.workflow import blocked_reason, contact_record, load_state, patient_ref, review_decisions


CLINIC_SOURCE = "Выгрузка клиники"

st.set_page_config(page_title="Ильфа · Возврат пациентов", page_icon="✚", layout="wide")
st.html(Path(__file__).resolve().parent / "ilfa" / "interface.css")


def import_view():
    with st.expander("Импорт визитов"):
        method = st.radio("Источник импорта", ("Файлы", "Путь к папке"), horizontal=True)
        if method == "Файлы":
            files = st.file_uploader(
                "Файлы выгрузки", type=["xlsx", "xls", "zip"], accept_multiple_files=True,
            )
            st.caption("Один XLSX, карточки XLS или ZIP с карточками.")
            can_import = bool(files)
        else:
            folder_path = st.text_input("Путь к папке с XLS", placeholder=r"C:\Выгрузки\Приёмы").strip().strip('"')
            st.caption("Подпапки тоже будут проверены. Укажите путь на компьютере, где запущено приложение.")
            can_import = bool(folder_path)

        if st.button("Импортировать визиты", type="primary", disabled=not can_import):
            try:
                with st.spinner("Читаю карточки и обновляю базу…"):
                    if method == "Файлы":
                        imported = read_uploaded_visits([(file.name, file) for file in files])
                    else:
                        folder = Path(folder_path).expanduser()
                        if not folder.is_dir():
                            raise ValueError("Папка не найдена. Проверьте путь к папке с XLS.")
                        imported = read_xls_batch([folder])
                    added, known = import_visits(DB_PATH, imported)
            except (ValueError, OSError, duckdb.Error) as exc:
                st.error(f"Импорт не выполнен. {exc}")
            else:
                st.session_state["ilfa-data-source"] = CLINIC_SOURCE
                if added:
                    st.session_state.pop(f"date-{CLINIC_SOURCE}", None)
                st.success(f"Новых визитов: {added}. Уже были в базе: {known}.")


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
        st.bar_chart(monthly["Выручка, ₽"], color="#365BD9")
    with right:
        st.markdown("#### Месячная динамика визитов")
        st.line_chart(monthly[["Все карточки", "Карточки с услугами"]], color=["#19284E", "#5375E8"])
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
        st.bar_chart(bucket_counts, color="#5375E8", sort=False)
        st.caption(f"Порог по данным · {calibrated} дн. Это начальная настройка для проверки в пилоте.")
    else:
        st.caption("Данных для оценки пока мало. В настройках используется стартовое значение 90 дней.")


with st.sidebar:
    st.html("""
<div class="ilfa-wordmark">
    <span class="ilfa-mark" aria-hidden="true">✚</span>
    <div><strong>Ильфа</strong><small>Рабочее место клиники</small></div>
</div>
""")
    page = st.radio("Разделы", ("Очередь", "Экономика", "Аналитика", "Пилот"), key="ilfa_nav")
    st.divider()
    st.subheader("Данные и отбор")
    import_view()
    has_database = DB_PATH.is_file()
    data_options = (CLINIC_SOURCE, "Демо") if has_database else ("Демо",)
    source = st.radio("Данные", data_options, horizontal=has_database, key="ilfa-data-source")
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
    st.info("Загрузите карточки визитов через «Импорт визитов» в боковой панели.")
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
all_groups = group_visits(all_visits)
aliases = {key: patient_name(history[-1]) or f"Пациент {min(visit.id for visit in history):06d}"
           for key, history in all_groups.items()}
with st.sidebar:
    return_days = st.number_input("Срок после единственного визита, дн.", 1, 730, calibrated,
                                  key=f"return-{source}-{calibrated}")
    st.caption(f"По текущей выборке · {calibrated} дн." if gaps else "Стартовое значение · 90 дн.")
    implant_days = st.number_input("Срок после установки имплантата, дн.", 1, 730, DEFAULT_IMPLANT_DAYS)
    st.caption("Срок согласует клиника. Начальная настройка взята из кейса.")
    review_days = st.number_input("Срок до сверки этапа лечения, дн.", 1, 730, DEFAULT_REVIEW_DAYS)
    with st.expander("Интервалы и частота контакта"):
        hygiene_days=st.number_input("После гигиены, дн.",1,730,180)
        ortho_days=st.number_input("После плановой ортодонтической коррекции, дн.",1,730,60)
        regular_days=st.number_input("Перерыв постоянного пациента, дн.",1,730,180)
        recent_days=st.number_input("Пауза после последней карточки, дн.",1,365,30)
        cooldown_days=st.number_input("Пауза после контакта, дн.",1,365,30)
        history_review=st.checkbox("Проверять более ранние этапы лечения",value=True)
        st.caption("Ранний этап требует ручной сверки по зубу и плану. Последующий визит не доказывает завершение.")
    with st.expander("Постоянные пациенты"):
        regular_min = st.number_input("Минимум дней с услугами", 2, 100, 3)
        high_threshold = st.number_input("Минимум расходов пациента, ₽", min_value=0, value=50_000, step=5_000)
    st.divider()
    if not demo:
        identified = sum(visit.patient_id is not None for visit in all_visits)
        st.caption(f"Карточек с ID пациента · {identified} из {len(all_visits)}")

PAGES = {
    "Очередь": ("С кем связаться?", "Проверьте причину отбора и выберите следующее действие."),
    "Экономика": ("Экономика клиники", "Выручка, удержание, затраты и сценарии безубыточности."),
    "Аналитика": ("Аналитика визитов", "Динамика, возврат пациентов и данные для настройки правил."),
    "Пилот": ("Пилот возврата", "Зафиксируйте группы и сравните состоявшиеся повторные визиты."),
}
title, description = PAGES[page]
st.html(f"""
<header class="ilfa-hero">
    <div>
        <span class="ilfa-overline">{'Демонстрация' if demo else 'Выгрузка клиники'}</span>
        <h1>{escape(title)}</h1>
        <p>{escape(description)}</p>
    </div>
    <div class="ilfa-hero-meta">
        Отбор на <strong>{day_label(as_of)}</strong>
        Данные до {day_label(observation_end)}
    </div>
</header>
""")
if feedback := st.session_state.pop("action_feedback", None):
    st.toast(feedback)
if as_of > observation_end:
    st.warning("Дата отбора позже конца выгрузки. Сверьте последующие визиты и записи перед контактом.")

workflow_path = DB_PATH.parent / ("workflow-demo.json" if demo else "workflow.json")
try:
    state = load_state(workflow_path)
except ValueError as exc:
    if page in {"Очередь", "Пилот"}:
        st.error(str(exc))
        st.stop()
    state = {"patients": {}, "drafts": []}

records = {key: contact_record(state, key, history) for key, history in all_groups.items()}
# An unidentified card with a matching name may belong to any of the known IDs.
identified_names = {visit.patient for visit in all_visits if visit.patient_id}
legacy_names = {visit.patient for visit in all_visits if not visit.patient_id}
ambiguous_names = identified_names & legacy_names
# The report date selects visit history. The queue acts on current contact decisions.
workflow_day = date.today() if page == "Очередь" else as_of
pilot_members, pilot_visits = active_members(state, workflow_day)
pilot_memberships = {}
for key, history in all_groups.items():
    if direct_member := pilot_members.get(patient_ref(key)):
        pilot_memberships[key] = direct_member["arm"]
    else:
        arms = {pilot_visits[visit.id]["arm"] for visit in history if visit.id in pilot_visits}
        if arms:
            pilot_memberships[key] = "Контроль" if "Контроль" in arms else "Контакт"
callbacks = {
    key for key, record in records.items()
    if record.get("outcome") == "Попросил перезвонить" and record.get("next_action")
    and record["next_action"] <= workflow_day.isoformat()
}
decisions = {
    key: review_decisions(state, key, history, workflow_day)
    for key, history in groups.items()
}
queue = contact_queue(groups, as_of, return_days, implant_days, review_days,
    hygiene_days=hygiene_days, ortho_days=ortho_days, regular_days=regular_days,
    history_review=history_review, recent_days=recent_days, regular_min=regular_min,
    closed_reviews={key: decision[0] for key, decision in decisions.items()},
    approved_reviews={key: decision[1] for key, decision in decisions.items()}, callbacks=callbacks)
metrics = analyze(visits, groups, observation_end, queue, regular_min, high_threshold)

blocks = {}
for candidate in queue:
    if candidate.needs_review:
        continue
    key = candidate.patient
    if any(visit.patient in ambiguous_names for visit in all_groups[key]):
        blocks[key] = "Нужен ID на всех карточках с этим именем"
    elif pilot_memberships.get(key) == "Контроль":
        blocks[key] = "Контрольная группа пилота"
    elif reason := blocked_reason(records[key], workflow_day, cooldown_days):
        blocks[key] = reason

if page == "Аналитика":
    analytics_view(visits, groups, aliases, metrics, observation_end, gaps, eligible, calibrated,
                   regular_min, high_threshold)
elif page == "Пилот":
    pilot_queue = [c for c in queue if c.patient not in blocks and c.patient not in pilot_memberships]
    pilot_view(pilot_queue, groups, aliases, metrics, as_of, state, workflow_path)
elif page == "Экономика":
    economy_view(visits, aliases, observation_end, DB_PATH.parent / ("costs-demo.json" if demo else "costs.json"))
else:
    queue_view(queue, groups, aliases, as_of, workflow_path, state, records, blocks, cooldown_days)
