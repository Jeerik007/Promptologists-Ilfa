from collections import Counter
from datetime import timedelta
import hashlib
from pathlib import Path
import tomllib

import duckdb
import pandas as pd
import streamlit as st

from ilfa.analysis import PILOT_SEED, PILOT_WINDOW, RETURN_WINDOW, analyze, assign_pilot, project_effect
from ilfa.demo import DEMO_DATE, demo_visits
from ilfa.rules import (
    CALIBRATION_WINDOW, DEFAULT_IMPLANT_DAYS, DEFAULT_REVIEW_DAYS, IMPLANT, RETURN, REVIEW, RULES,
    calibration, contact_queue, group_visits,
    HYGIENE, ORTHO, REGULAR, INTERNAL_RULES,
)
from ilfa.storage import DB_PATH, read_visits
from ilfa.generation import GigaChatClient, GenerationError, TONES, LIMITS, PROMPT_VERSION, build_context, generate_draft
from ilfa.workflow import STATUSES, blocked_reason, load_state, patient_ref, save_draft, save_patient
from ilfa.views_economics import economy_view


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


def configured_gigachat_client():
    fields=("credentials","access_token","scope","model","base_url","auth_url","ca_bundle")
    local_config=Path(__file__).resolve().parent/".streamlit"/"secrets.toml"
    try:
        if local_config.is_file():
            section=tomllib.loads(local_config.read_text(encoding="utf-8-sig")).get("gigachat",{})
        else:
            try:
                section=st.secrets.get("gigachat",{})
            except (FileNotFoundError,KeyError):
                section={}
        options={field:section[field] for field in fields if section.get(field)}
        if any(not isinstance(value,str) for value in options.values()):
            raise ValueError("Settings must be strings")
    except (OSError,ValueError,AttributeError,TypeError) as exc:
        raise GenerationError("Не удалось прочитать настройки [gigachat] в secrets.toml. Проверьте формат TOML") from exc
    signature=hashlib.sha256(("tls-v2:"+repr(sorted(options.items()))).encode()).hexdigest()
    if st.session_state.get("gigachat_client_signature") != signature:
        st.session_state.gigachat_client=GigaChatClient(**options)
        st.session_state.gigachat_client_signature=signature
    return st.session_state.gigachat_client


def queue_view(queue, groups, aliases, return_days, as_of, workflow_path, cooldown_days=30):
    if not queue:
        st.info("При текущих порогах очередь пуста. Можно изменить дату отбора или пороги.")
        return

    st.markdown("#### Очередь администратора")
    try:
        state = load_state(workflow_path)
    except ValueError as exc:
        st.error(str(exc))
        return
    blocked = {c.patient: blocked_reason(state["patients"].get(patient_ref(c.patient),{}),as_of,cooldown_days)
               for c in queue if c.action.rule not in INTERNAL_RULES}
    count_blocked = sum(bool(v) for v in blocked.values())
    st.caption(f"Исключены из контактов по статусу или паузе: {count_blocked}")
    show_blocked = st.checkbox("Показать исключённых пациентов",value=False)
    if not show_blocked:
        queue = [c for c in queue if not blocked.get(c.patient)]
    if not queue:
        st.info("Все кандидаты исключены по статусу. Включите показ исключённых для сверки.")
        return
    counts = Counter(c.action.rule for c in queue)
    st.caption(f"{len(queue)} групп пациентов · " + " · ".join(f"{r}: {counts[r]}" for r in RULES if counts[r]))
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
        review = signal.rule in INTERNAL_RULES
        st.subheader("Проверка сотрудником" if review else "Черновик сообщения")
        st.caption("Сначала проверьте план лечения в системе клиники." if review else
                   "Проверьте уместность контакта и отредактируйте текст перед использованием.")
        if review:
            st.info("Это внутренняя задача. Генерация сообщений доступна для приглашений: выберите, например, «Вернуть после одного визита» в причине контакта.")
        editor_key=f"draft-{workflow_path.stem}-{signal.rule}-{signal.visit.id}"
        if not review:
            record=state["patients"].get(patient_ref(patient),{})
            status=st.selectbox("Статус контакта",STATUSES,
                index=STATUSES.index(record.get("status")) if record.get("status") in STATUSES else 0,
                key=f"status-{workflow_path.stem}-{patient_ref(patient)}")
            if st.button("Сохранить статус",key=f"save-status-{signal.visit.id}"):
                try:
                    save_patient(patient,status,path=workflow_path)
                    st.rerun()
                except (ValueError,OSError) as exc:
                    st.error(f"Статус не сохранён: {exc}")
            reason=blocked.get(patient,"")
            if reason:
                st.warning("Контакт исключён: "+reason)
            channel=st.selectbox("Канал",tuple(LIMITS),key=f"channel-{signal.visit.id}")
            tone=st.selectbox("Стиль",TONES,key=f"tone-{signal.visit.id}")
            verified=st.checkbox("Проверены возможность контакта, отсутствие будущей записи, актуальность плана и получатель (пациент или представитель)",
                                 key=f"verified-{workflow_path.stem}-{as_of}-{signal.rule}-{signal.visit.id}-{signal.threshold}")
            allowed=verified and not reason and record.get("status")=="Можно связаться"
            if not allowed:
                st.caption("Для генерации сохраните статус «Можно связаться» и подтвердите сверку.")
            with st.expander("Какие данные получит ИИ"):
                st.json(build_context(candidate,channel,tone))
                st.caption("Фамилия, имя, номера карточек, суммы, даты, врачи, комментарии и исходные названия услуг не передаются.")
            client=None
            try:
                client=configured_gigachat_client()
                if client.configured:
                    st.caption(f"GigaChat: ключ найден · модель {client.model}")
                else:
                    st.warning("Ключ GigaChat не найден. При генерации будет использован шаблон.")
            except GenerationError as exc:
                st.error(str(exc))
            if st.button("Проверить подключение GigaChat",disabled=client is None or not client.configured,
                         key=f"check-gigachat-{signal.visit.id}"):
                try:
                    with st.spinner("Проверяю авторизацию и доступные модели…"):
                        connection=client.check_connection()
                    if connection["model_available"]:
                        st.success("Подключение работает. Авторизация пройдена, выбранная модель доступна.")
                    else:
                        st.warning("Авторизация пройдена, но выбранная модель не найдена. Доступны: "+", ".join(connection["models"]))
                except GenerationError as exc:
                    st.error(str(exc))
            if st.button("Сгенерировать через GigaChat",disabled=not allowed or client is None,key=f"generate-{signal.visit.id}"):
                try:
                    with st.spinner("Готовлю черновик…"):
                        generated=generate_draft(candidate,channel,tone,client,verified=allowed)
                    st.session_state[editor_key]=generated.text
                    st.session_state[editor_key+"-meta"]={"provider":generated.provider,"model":generated.model,
                        "reason":generated.fallback_reason,"channel":channel,"original":generated.text}
                except GenerationError as exc:
                    st.error(str(exc))
            meta=st.session_state.get(editor_key+"-meta",{})
            if meta.get("reason"):
                st.info(meta["reason"]+". Показан резервный шаблон.")
            elif meta:
                st.caption("Источник: "+meta.get("provider","")+" · "+meta.get("model",""))
        st.session_state.setdefault(editor_key,signal.message)
        text=st.text_area("Заметка для сотрудника" if review else "Текст сообщения",
                          height=170, key=editor_key)
        if not review:
            st.caption(f"{len(text)} из {LIMITS[channel]} символов. Проверка текста сотрудником обязательна.")
            if st.button("Сохранить редакцию черновика",disabled=not allowed or len(text)>LIMITS[channel],
                         key=f"save-draft-{signal.visit.id}"):
                try:
                    provider=meta.get("provider","Шаблон / редакция")
                    if meta and text != meta.get("original"):
                        provider += " + редакция сотрудника"
                    save_draft(patient,signal.rule,text,provider,
                               meta.get("model",""),channel,PROMPT_VERSION,path=workflow_path)
                    state=load_state(workflow_path)
                    st.success("Редакция сохранена. Отправку выполните в системе клиники.")
                except (ValueError,OSError) as exc:
                    st.error(f"Черновик не сохранён: {exc}")
            with st.expander("История редакций"):
                saved=[d for d in state["drafts"] if d.get("patient_ref")==patient_ref(patient)]
                if saved:
                    st.dataframe(pd.DataFrame([{k:d.get(k) for k in ("saved_at","rule","text","provider","model","channel")}
                                               for d in reversed(saved[-20:])]),hide_index=True,width="stretch")
                else:
                    st.caption("Сохранённых редакций пока нет.")
            with st.expander("Зафиксировать состоявшийся контакт"):
                contact_day=st.date_input("Фактическая дата контакта",value=as_of,max_value=as_of,key=f"contact-day-{signal.visit.id}")
                contacted=st.checkbox("Контакт действительно состоялся в системе клиники",key=f"contacted-{signal.visit.id}")
                if st.button("Записать контакт и включить паузу",disabled=not contacted or not allowed,key=f"log-contact-{signal.visit.id}"):
                    try:
                        save_patient(patient,"Можно связаться",contact_day,path=workflow_path)
                        st.rerun()
                    except (ValueError,OSError) as exc:
                        st.error(f"Контакт не сохранён: {exc}")
    st.caption(f"Порог возврата: {return_days} дн. Сначала внутренние проверки, затем контроль и приглашения. "
               "Пороги гигиены и ортодонтии — настройки отбора, которые согласует клиника.")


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
    filter_rule = st.selectbox("Сегмент для пилота", ("Все контактные сценарии", *[r for r in RULES if r not in INTERNAL_RULES]))
    candidates = [c for c in queue if c.action.rule not in INTERNAL_RULES and
                  filter_rule in {"Все контактные сценарии", c.action.rule}]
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
    with st.expander("Новые сценарии и частота контактов"):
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
    st.caption("Импорт новых .xls выполняется локально через команду из README.")

queue = contact_queue(groups, as_of, return_days, implant_days, review_days,
    hygiene_days=hygiene_days,ortho_days=ortho_days,regular_days=regular_days,
    history_review=history_review,recent_days=recent_days)
metrics = analyze(visits, groups, observation_end, queue, regular_min, high_threshold)
st.caption(f"{'Учебные карточки' if demo else 'Выгрузка клиники'} · отбор на {day_label(as_of)} · "
           f"данные до {day_label(observation_end)}")
if demo and not has_database:
    st.caption("Для анализа выгрузки клиники загрузите исходный Excel по инструкции в README.")
if as_of > observation_end:
    st.warning("Дата отбора позже конца выгрузки. Последующие визиты и записи неизвестны; перед контактом нужна актуальная сверка.")
workflow_path=DB_PATH.parent/("workflow-demo.json" if demo else "workflow.json")
try:
    workflow_state=load_state(workflow_path)
    pilot_queue=[c for c in queue if not blocked_reason(workflow_state["patients"].get(patient_ref(c.patient),{}),as_of,cooldown_days)]
except ValueError:
    pilot_queue=[]

page = st.segmented_control("Раздел", ("Очередь", "Экономика", "Аналитика", "Пилот"), default="Очередь", label_visibility="collapsed")
if page == "Аналитика":
    analytics_view(visits, groups, aliases, metrics, observation_end, gaps, eligible, calibrated,
                   regular_min, high_threshold)
elif page == "Пилот":
    pilot_view(pilot_queue, groups, aliases, metrics, as_of)
elif page == "Экономика":
    economy_view(visits,aliases,observation_end,DB_PATH.parent/("costs-demo.json" if demo else "costs.json"))
else:
    queue_view(queue, groups, aliases, return_days, as_of,workflow_path,cooldown_days)
