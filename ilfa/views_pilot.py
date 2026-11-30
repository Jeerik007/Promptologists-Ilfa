from collections import Counter
from datetime import date, timedelta

import pandas as pd
import streamlit as st

from ilfa.analysis import PILOT_WINDOW, assign_pilot, project_effect
from ilfa.pilot import ARMS, RESULTS, save_pilot, save_result, summarize
from ilfa.rules import INTERNAL_RULES, RULES
from ilfa.ui_format import day_label, number


def pilot_view(queue, groups, aliases, metrics, as_of, state, workflow_path):
    create, results = st.tabs(("Сформировать пилот", "Сравнить результаты"))
    with create:
        st.subheader("Распределение пациентов")
        st.caption("Сверьте возможность контакта и записи перед фиксацией. Контрольная группа получает обычное обслуживание.")
        filter_rule = st.selectbox("Сегмент для пилота", ("Все контактные сценарии", *[r for r in RULES if r not in INTERNAL_RULES]))
        candidates = [c for c in queue if c.action.rule not in INTERNAL_RULES
                      and filter_rule in {"Все контактные сценарии", c.action.rule}]
        excluded = st.multiselect("Исключить после сверки", [c.patient for c in candidates],
                                  format_func=aliases.__getitem__)
        assigned = assign_pilot([c for c in candidates if c.patient not in excluded])
        counts = Counter(assigned.values())
        end = as_of + timedelta(days=PILOT_WINDOW)
        dates = (day_label(as_of), day_label(end))
        cols = st.columns(3)
        cols[0].metric("В выборке пилота", len(assigned))
        cols[1].metric("Группа контакта", counts["Контакт"])
        cols[2].metric("Группа контроля", counts["Контроль"])
        st.caption(f"Черновое распределение 1:1 · {dates[0]} — {dates[1]}.")
        if len(assigned) >= 2:
            table = pd.DataFrame([{
                "Пациент": aliases[p], "Номер визита для сверки": groups[p][0].id,
                "Группа": group, "Дата распределения": dates[0], "Наблюдать до": dates[1],
            } for p, group in assigned.items()])
            st.download_button("Скачать черновое распределение (CSV)", table.to_csv(index=False).encode("utf-8-sig"),
                               file_name=f"ilfa-pilot-{as_of}.csv", mime="text/csv")
            with st.form("freeze-pilot"):
                name = st.text_input("Название пилота", max_chars=80)
                verified = st.checkbox("Актуальные записи и возможность контакта сверены")
                if st.form_submit_button("Зафиксировать группы", type="primary"):
                    try:
                        if not verified:
                            raise ValueError("Подтвердите сверку перед запуском")
                        save_pilot(name, as_of, assigned, {p: groups[p][0].id for p in assigned}, workflow_path)
                        st.session_state.action_feedback = "Группы сохранены. Исходы можно внести на вкладке «Сравнить результаты»."
                        st.rerun()
                    except (ValueError, OSError) as exc:
                        st.error(str(exc))
        else:
            st.info("Для распределения нужно минимум два пациента.")
        pilot_economics(metrics, counts["Контакт"])
    with results:
        pilot_results(state, workflow_path)


def pilot_results(state, workflow_path):
    pilots = state.get("pilots", {})
    if not pilots:
        st.info("Зафиксируйте распределение, чтобы регистрировать исходы и сравнивать группы.")
        return
    pilot_id = st.selectbox("Пилот", list(reversed(pilots)), format_func=lambda key: pilots[key]["name"])
    pilot = pilots[pilot_id]
    start, end = date.fromisoformat(pilot["start"]), date.fromisoformat(pilot["end"])
    st.caption(f"Окно повторного визита · после {day_label(start)} по {day_label(end)} включительно.")
    totals = summarize(pilot)
    complete = date.today() >= end and all(totals[arm]["checked"] == totals[arm]["assigned"] for arm in ARMS)
    st.dataframe(pd.DataFrame([{
        "Группа": arm, "Назначено": stats["assigned"], "Сверено": stats["checked"],
        "Визит состоялся": stats["returned"], "Не сверено": stats["assigned"] - stats["checked"],
        "Доля повторных визитов": f"{stats['returned'] / stats['assigned']:.1%}" if complete else "—",
    } for arm, stats in totals.items()]), hide_index=True, width="stretch")
    if complete:
        rates = [totals[arm]["returned"] / totals[arm]["assigned"] for arm in ARMS]
        st.metric("Разница между группами", f"{(rates[0] - rates[1]) * 100:+.1f} п.п.")
        st.caption("Доли рассчитаны от всех участников в исходных группах.")
    else:
        st.caption("Итоговые доли появятся после окончания окна и сверки всех участников.")
    members = pilot["members"]
    labels = {ref: f"Визит № {item['visit_id']} · {item['arm']}" for ref, item in members.items()}
    with st.expander("Реестр участников"):
        st.dataframe(pd.DataFrame([{
            "Номер визита": item["visit_id"], "Группа": item["arm"],
            "Результат": pilot["results"].get(ref, {}).get("outcome", RESULTS[0]),
            "Дата": pilot["results"].get(ref, {}).get("date"),
        } for ref, item in members.items()]), hide_index=True, width="stretch")
    if date.today() <= start:
        st.info("Внесение результатов откроется после даты распределения.")
        return
    ref = st.selectbox("Участник для сверки", list(members), format_func=labels.__getitem__, key=f"pilot-member-{pilot_id}")
    previous = pilot["results"].get(ref)
    with st.form(f"pilot-result-{pilot_id}-{ref}"):
        options = RESULTS[1:] if date.today() >= end else (RESULTS[1],)
        outcome = st.selectbox("Подтверждённый исход", options,
                               index=options.index(previous["outcome"]) if previous else 0)
        day = st.date_input("Дата визита или дата сверки при его отсутствии",
                            value=date.fromisoformat(previous["date"]) if previous else min(end, date.today()),
                            min_value=start + timedelta(days=1), max_value=date.today(), format="DD.MM.YYYY")
        if st.form_submit_button("Сохранить исход", type="primary"):
            try:
                save_result(pilot_id, ref, outcome, day, workflow_path)
                st.session_state.action_feedback = "Исход сохранён."
                st.rerun()
            except (ValueError, OSError) as exc:
                st.error(str(exc))


def pilot_economics(metrics, contact_count):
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
            contact_count, average_check, margin / 100, cost, delta / 100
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
