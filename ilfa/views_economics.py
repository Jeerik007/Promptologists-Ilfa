"""Streamlit views for observed values and explicitly labelled scenarios."""
import json
from dataclasses import asdict
from pathlib import Path

import pandas as pd
import streamlit as st

from ilfa.economics import ServiceCost, decimal, observed_economics, scenario_ltv


def fmt(value, precision=0):
    return "Нет данных" if value is None else f"{value:,.{precision}f}".replace(","," ").replace(".",",")


def money(value):
    return None if value is None else float(value)


def read_costs(path):
    if not path.exists():
        return {}, {}
    try:
        data=json.loads(path.read_text(encoding="utf-8"))
        overhead=data.get("overhead",{})
        if not isinstance(overhead,dict):
            raise ValueError("Некорректные месячные расходы")
        normalized={}
        for field in ("fixed","marketing"):
            value=decimal(overhead.get(field))
            if value is not None and value < 0:
                raise ValueError("Месячные расходы не могут быть отрицательными")
            normalized[field]=None if value is None else float(value)
        return {k:ServiceCost(**v) for k,v in data.get("services",{}).items()},normalized
    except (ValueError,TypeError,AttributeError,OSError) as exc:
        raise ValueError("Не удалось прочитать затраты. Проверьте costs.json; исходный файл не изменён.") from exc


def economy_view(visits, aliases, observation_end, config_path: Path):
    st.subheader("Экономика клиники")
    st.caption("Начисления из выгрузки · группировка по ID пациента, при его отсутствии — по фамилии и имени · "
               "все расчёты ограничены датой окончания доступных данных.")
    try:
        costs,overhead=read_costs(config_path)
    except ValueError as exc:
        st.error(str(exc))
        return
    result=observed_economics(visits,observation_end,costs,overhead.get("fixed"),overhead.get("marketing"))
    if result["empty"]:
        st.info("Нет визитов в выбранном периоде.")
        return
    tabs=st.tabs(["LTV и удержание","Услуги и затраты","Месяцы и сезонность","Модель экономики"])
    with tabs[0]:
        ltv_view(result,aliases)
    with tabs[1]:
        services_view(result,costs,overhead,config_path)
    with tabs[2]:
        months_view(result)
    with tabs[3]:
        model_view(result)


def ltv_view(result,aliases):
    stats=result["patient_stats"]
    a,b,c,d=st.columns(4)
    a.metric("Начислено за период, ₽",fmt(result["revenue"]))
    b.metric("Среднее на группу пациента, ₽",fmt(stats["mean"]))
    c.metric("Медиана на группу пациента, ₽",fmt(stats["median"]))
    d.metric("Доля начислений у верхних 20%", "Нет данных" if result["top20_share"] is None else f"{result['top20_share']:.1%}")
    st.caption(f"Накопленная выручка за доступный период: суммы известны у {stats['known']} из {stats['n']} групп. "
               f"Верхние 20% — {result['top20_n']} групп с известными суммами, округление вверх. "
               "Это наблюдаемая ценность по выручке, а не полный пожизненный LTV или прибыль.")
    st.markdown("#### Выручка на пациента за одинаковое окно")
    horizon=st.selectbox("Дней после первого наблюдаемого визита с услугой",(30,90,180,365),index=1)
    rows=[r for r in result["ltv_windows"] if r["horizon"]==horizon]
    if not rows:
        st.info("В выгрузке нет визитов с указанными услугами для построения когорт.")
        return
    eligible=sum(r["n"] for r in rows)
    known=sum(r["known"] for r in rows)
    weighted=sum((r["mean"]*r["known"] for r in rows if r["mean"] is not None),0)/known if known else None
    a,b,c=st.columns(3)
    a.metric(f"Выручка на пациента за {horizon} дней, ₽",fmt(weighted))
    b.metric("Групп с полным окном",eligible)
    c.metric("Повторный визит за окно",f"{sum(r['returned'] for r in rows)/eligible:.1%}" if eligible else "Нет данных")
    st.caption(f"Общее среднее взвешено по {known} группам с известной суммой, а не по средним когорт.")
    table=pd.DataFrame([{"Когорта первого визита":r["cohort"],"Всего в когорте":r["cohort_size"],
        "Полное окно":r["n"],"С известной суммой":r["known"],"Среднее, ₽":money(r["mean"]),
        "Медиана, ₽":money(r["median"]),"Повтор за окно, %":None if r["return_rate"] is None else 100*r["return_rate"]}
        for r in rows])
    st.dataframe(table,hide_index=True,width="stretch")
    observed=table.dropna(subset=["Среднее, ₽"])
    if not observed.empty:
        st.bar_chart(observed.set_index("Когорта первого визита")[["Среднее, ₽"]],color="#365BD9")
    else:
        st.info("Ни у одной когорты ещё нет полного окна такой длины.")
    st.caption("Окно включает первый день и следующие N−1 дней. В знаменателе только группы с полным окном. "
               "Повтор — другой день с указанной услугой. Когорта означает первое появление в файле, "
               "а не доказанное привлечение нового пациента. Неполные и отсутствующие суммы не заменяются нулём; "
               "при частично известных суммах показан их известный итог.")
    st.markdown("#### Удержание по календарным месяцам")
    retention=pd.DataFrame(result["retention"]).rename(columns={"cohort":"Когорта","n":"Групп"})
    for col in [f"M{i}" for i in range(12)]:
        if col in retention:
            retention[col]=retention[col].map(lambda v: None if pd.isna(v) else round(v*100,1))
    st.dataframe(retention,hide_index=True,width="stretch")
    st.caption("Значения в %. M0 — месяц первого наблюдаемого визита, M1 — следующий календарный месяц. "
               "Активность подтверждается названием услуги. Незакрытые месяцы не оцениваются. "
               "Это помесячная активность, а не доля непрерывно удержанных пациентов.")
    with st.expander("Показатели по группам пациентов"):
        frame=pd.DataFrame([{"Пациент":aliases.get(p["patient"],"Неизвестная группа"),
            "Начислено, ₽":money(p["revenue"]),"Дней с услугами":p["visit_days"],
            "Первый визит с услугой":p["first"],"Последняя карточка":p["last"],
            "Дней после карточки":p["recency"]} for p in result["patients"]])
        st.dataframe(frame,hide_index=True,width="stretch")
        st.download_button("Скачать показатели пациентов",frame.to_csv(index=False).encode("utf-8-sig"),
                           "ilfa-patient-economics.csv","text/csv")


def services_view(result,costs,overhead,path):
    st.markdown("#### Рейтинг услуг")
    st.caption("Выручка подтверждается полем «Сумма». Вклад = начисления − материалы − лаборатория − "
               "прочие переменные затраты − доля врача. Это вклад в покрытие постоянных расходов, не чистая прибыль.")
    sort=st.radio("Ранжировать по",("Начислениям","Вкладу","Вкладу за час"),horizontal=True)
    field={"Начислениям":"revenue","Вкладу":"contribution","Вкладу за час":"contribution_per_hour"}[sort]
    rows=sorted(result["services"],key=lambda r:(r[field] is None,-(r[field] or 0),r["service"]))
    if not rows:
        st.info("Нет строк услуг для рейтинга и ввода затрат.")
        return
    table=pd.DataFrame([{"Услуга":r["service"],"Категория":r["category"],"Строк":r["lines"],
        "Пациентов":r["patients"],"Начислено, ₽":float(r["revenue"]),
        "Среднее за строку, ₽":money(r["average_line"]),"Строк с затратами":r["costed_lines"],
        "Вклад, ₽":money(r["contribution"]),"Маржа вклада, %":None if r["margin"] is None else float(r["margin"]*100),
        "Вклад за час, ₽":money(r["contribution_per_hour"])} for r in rows])
    st.dataframe(table,hide_index=True,width="stretch",height=430)
    coverage=result["cost_coverage"]
    st.caption(f"Затраты рассчитаны для {coverage:.1%} начислений." if coverage is not None else "Нет начислений для оценки покрытия затратами.")
    if not result["all_costed"]:
        st.info("Рейтинг прибыльности неполный: неизвестные затраты показаны как «Нет данных». Введите затраты ниже. "
                "Стоимость неизвестного количества единиц также не рассчитывается.")
    st.download_button("Скачать рейтинг услуг",table.to_csv(index=False).encode("utf-8-sig"),
                       "ilfa-services-economics.csv","text/csv")
    grouped=table.groupby("Категория",as_index=False)["Начислено, ₽"].sum().sort_values("Начислено, ₽",ascending=False)
    st.bar_chart(grouped.set_index("Категория"),color="#365BD9")
    st.caption("Категории назначены явным словарём названий. «Прочее» требует ручной разметки; исходные услуги сохранены.")
    with st.expander("Ввести или изменить затраты",expanded=False):
        st.write("Все поля затрат должны быть заполнены для расчёта вклада. Ноль означает подтверждённое отсутствие "
                 "затраты. Пустое поле означает, что значение неизвестно. Доля врача рассчитывается от начисления.")
        category_name=st.selectbox("Категория для ввода",["Все",*sorted({r["category"] for r in rows})])
        selected=[r for r in rows if category_name=="Все" or r["category"]==category_name]
        names={"materials":"Материалы за ед., ₽","laboratory":"Лаборатория за ед., ₽", "other":"Прочие за ед., ₽",
               "clinician_pct":"Доля врача, %","minutes":"Время за ед., мин"}
        frame=pd.DataFrame([{"Услуга":r["service"],**{label:money(getattr(costs.get(r["service"],ServiceCost()),field))
                    for field,label in names.items()}} for r in selected])
        for label in names.values():
            frame[label]=pd.to_numeric(frame[label]).astype("Float64")
        configurations={label:st.column_config.NumberColumn(label,min_value=0,
            max_value=100 if field=="clinician_pct" else None,step=0.1) for field,label in names.items()}
        edited=st.data_editor(frame,disabled=["Услуга"],hide_index=True,width="stretch",
                              column_config=configurations,key=f"cost-editor-{category_name}")
        x,y=st.columns(2)
        fixed=x.number_input("Постоянные расходы за месяц, ₽",min_value=0.0,value=overhead.get("fixed"),step=10000.0,
                             help="Аренда, постоянная часть зарплаты, административные расходы. Не включайте уже учтённые переменные затраты.")
        marketing=y.number_input("Маркетинг за месяц, ₽",min_value=0.0,value=overhead.get("marketing"),step=1000.0)
        st.caption("Месячные расходы — сценарий одинаковой суммы для каждого месяца. Для неполного месяца "
                   "распределяются пропорционально календарным дням. Пустое значение оставляет результат неизвестным.")
        if st.button("Сохранить затраты и пересчитать"):
            try:
                merged=dict(costs)
                for row in edited.to_dict("records"):
                    values={field:None if pd.isna(row[label]) else row[label] for field,label in names.items()}
                    merged[row["Услуга"]]=ServiceCost(**values)
                payload={"services":{k:asdict(v) for k,v in merged.items()},"overhead":{"fixed":fixed,"marketing":marketing}}
                from ilfa.workflow import save_state
                save_state(payload,path)
                st.rerun()
            except (ValueError,OSError) as exc:
                st.error(f"Затраты не сохранены: {exc}")


def months_view(result):
    st.markdown("#### Помесячная динамика")
    st.info("Один год показывает различия месяцев. Для вывода о повторяющейся сезонности нужны дополнительные годы.")
    table=pd.DataFrame([{"Месяц":m["month"],"Полный месяц":m["complete"],"Дней наблюдения":m["days"],
        "Карточек":m["cards"],"Активных пациентов":m["patients"],"Дней приёмов пациентов":m["visit_days"],
        "Впервые в выгрузке":m["first_observed"],"Начислено, ₽":float(m["revenue"]),
        "Начислено за календ. день, ₽":float(m["revenue_per_calendar_day"]),
        "Среднее за день пациента, ₽":money(m["average_day"]),
        "Индекс к среднему дню, %":None if m["daily_index"] is None else float(m["daily_index"]*100)} for m in result["months"]])
    st.bar_chart(table.set_index("Месяц")[["Начислено, ₽"]],color="#365BD9")
    left,right=st.columns(2)
    with left:
        st.line_chart(table.set_index("Месяц")[["Активных пациентов","Дней приёмов пациентов"]])
    with right:
        st.line_chart(table.set_index("Месяц")[["Начислено за календ. день, ₽"]],color="#5375E8")
    st.dataframe(table,hide_index=True,width="stretch")
    st.caption("Карточка не всегда означает состоявшийся приём. Активность — наличие названия услуги. "
               "Несколько карточек одного пациента в один день считаются одним днём приёма. "
               "Нормирование использует календарные дни, не рабочие дни или часы кресла. "
               "Нулевой месяц включён, если он лежит внутри периода наблюдения. Индекс рассчитан только для полных месяцев.")


def model_view(result):
    st.markdown("#### Покрытие расходов и безубыточность")
    table=pd.DataFrame([{"Месяц":m["month"],"Начислено, ₽":float(m["revenue"]),
        "Вклад по известной части, ₽":float(m["contribution_known"]),"Вклад по всем услугам, ₽":money(m["contribution"]),
        "Постоянные расходы, ₽":money(m["fixed_cost"]),"Маркетинг, ₽":money(m["marketing_cost"]),
        "Операционный результат, ₽":money(m["operating_result"]),
        "Выручка безубыточности, ₽":money(m["break_even_revenue"])} for m in result["months"]])
    st.dataframe(table,hide_index=True,width="stretch")
    st.caption("Операционный результат = вклад по всем услугам − постоянные расходы − маркетинг. "
               "При неполном покрытии затратами результат не оценивается. Безубыточность предполагает сохранение "
               "наблюдаемого сочетания услуг и положительной маржи вклада. Налоги, проценты и инвестиции отдельно не учтены. "
               "Известный вклад по части услуг нельзя считать результатом всей клиники.")
    st.markdown("#### Сценарий будущей ценности пациента")
    st.write("Задайте допущения. Этот расчёт не является прогнозом, обученным на выгрузке.")
    a,b,c=st.columns(3)
    average=a.number_input("Начисления за визит в сценарии, ₽",min_value=0.0,value=5000.0,step=100.0)
    frequency=b.number_input("Визитов за активный год",min_value=0.0,value=2.0,step=0.5)
    retention=c.number_input("Вероятность остаться на следующий год, %",min_value=0,max_value=100,value=60)
    a,b,c=st.columns(3)
    rate=a.number_input("Маржа вклада в сценарии, %",min_value=0,max_value=100,value=45)
    discount=b.number_input("Годовая ставка дисконтирования, %",min_value=0,max_value=100,value=15)
    years=c.number_input("Горизонт, лет",min_value=1,max_value=20,value=3)
    cac=st.number_input("Стоимость привлечения пациента (CAC), ₽",min_value=0.0,value=0.0,step=100.0)
    scenario=scenario_ltv(average,frequency,retention/100,int(years),rate/100,discount/100,cac)
    a,b,c=st.columns(3)
    a.metric("Будущая выручка в сценарии, ₽",fmt(scenario["revenue"]))
    b.metric("Дисконтированный вклад, ₽",fmt(scenario["contribution_pv"]))
    c.metric("Вклад после CAC, ₽",fmt(scenario["after_cac"]))
    st.dataframe(pd.DataFrame([{"Год":r["year"],"Вероятность активности, %":float(r["probability"]*100),
        "Ожидаемые начисления, ₽":float(r["revenue"]),"Дисконтированный вклад, ₽":float(r["discounted_contribution"])}
        for r in scenario["rows"]]),hide_index=True,width="stretch")
    st.caption("Первый год начинается с вероятности активности 100%. Затем она ежегодно умножается на удержание. "
               "Вклад каждого года дисконтируется к началу сценария; CAC вычитается один раз. "
               "Все начальные значения — учебные допущения. Постоянные расходы в этот показатель не включены.")
