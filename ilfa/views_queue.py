from datetime import date
import hashlib
from pathlib import Path
import tomllib

import pandas as pd
import streamlit as st

from ilfa.generation import (
    GigaChatClient, GenerationError, TONES, LIMITS, PROMPT_VERSION, build_context,
    contact_name, edit_review_note, generate_draft, validate_personalized_message,
    CONTACT_REASON_LIMIT, CONTACT_SITUATIONS, REPLY_OPTIONS, VISIT_WINDOWS,
)
from ilfa.rules import RULES
from ilfa.ui_format import day_label, money
from ilfa.workflow import (
    CONTACT_OUTCOMES, STATUSES, confirm_review, load_state, patient_ref,
    record_contact, save_draft, save_patient,
)


def configured_gigachat_client():
    fields=("credentials","access_token","scope","model","base_url","auth_url","ca_bundle")
    local_config=Path(__file__).resolve().parents[1]/".streamlit"/"secrets.toml"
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


def queue_view(queue, groups, aliases, as_of, workflow_path, state, records, blocks, cooldown_days):
    visible = [candidate for candidate in queue if not blocks.get(candidate.patient)]
    reviews = sum(candidate.needs_review for candidate in visible)
    columns = st.columns(3, gap="small")
    columns[0].metric("Внутренние проверки", reviews)
    columns[1].metric("Кандидаты на контакт", len(visible) - reviews)
    columns[2].metric("Вне активной очереди", len(queue) - len(visible))

    with st.container(key="queue_panel"):
        st.subheader("Очередь администратора")
        search_col, rule_col, status_col = st.columns([1, 1.4, 1])
        query = search_col.text_input("Поиск", placeholder="Пациент или № визита").strip().casefold()
        rule = rule_col.selectbox("Причина отбора", ("Все причины", *RULES))
        scope = status_col.selectbox("Показать", ("Активные", "Все", "Исключённые"))
        filtered = [
            candidate for candidate in queue
            if (rule == "Все причины" or rule == candidate.action.rule)
            and (scope == "Все" or bool(blocks.get(candidate.patient)) == (scope == "Исключённые"))
            and (not query or query in aliases[candidate.patient].casefold()
                 or any(query.removeprefix("№").strip() == str(visit.id) for visit in groups[candidate.patient]))
        ]
        if not filtered:
            st.info("Очередь пуста для выбранных условий. Измените поиск или фильтры.")
            return
        patients = [candidate.patient for candidate in filtered]
        if st.session_state.get("queue_patient") not in patients:
            st.session_state.queue_patient = patients[0]
        table_signature = hashlib.sha256(repr(patients).encode()).hexdigest()[:12]
        table_key = f"queue-table-{table_signature}-{st.session_state.get('queue_revision', 0)}"

        def select_patient():
            rows = st.session_state[table_key].selection.rows
            if rows:
                st.session_state.queue_patient = patients[rows[0]]

        rows = []
        for candidate in filtered:
            patient = candidate.patient
            record = records[patient]
            needs_review = candidate.needs_review
            blocked = blocks.get(patient)
            is_callback = record.get("outcome") == "Попросил перезвонить" and not blocked
            if needs_review:
                next_step = "Сверить этап"
            elif record.get("next_action") and (not blocked or blocked.startswith("Следующее действие")):
                next_step = day_label(date.fromisoformat(record["next_action"]))
            elif blocked:
                next_step = "Сверить ограничение"
            elif candidate.invitation_approved:
                next_step = "Подготовить сообщение" if record.get("status") == "Можно связаться" else "Подтвердить возможность контакта"
            else:
                next_step = "Сверить возможность контакта"
            rows.append({
                "Пациент": aliases[patient],
                "Причина": candidate.action.rule,
                "Приоритет": "Сверка" if needs_review else "Перезвонить" if is_callback else "Контакт",
                "Статус": blocked or record.get("status", STATUSES[0]),
                "Следующее действие": next_step,
                "Просрочка, дн.": candidate.action.days - candidate.action.threshold,
            })
        st.dataframe(pd.DataFrame(rows), key=table_key, on_select=select_patient,
                     selection_mode="single-row", hide_index=True, width="stretch",
                     height=min(245, 38 + 35 * len(rows)),
                     column_config={"Причина": st.column_config.TextColumn(width=280),
                                    "Приоритет": st.column_config.TextColumn(width=105)})
        position = patients.index(st.session_state.queue_patient)
        info, before, after = st.columns([2, 1, 1], gap="small")
        info.caption(f"Выбран {position + 1} из {len(patients)} · {aliases[patients[position]]}")

        def move_patient(offset):
            st.session_state.queue_patient = patients[position + offset]
            st.session_state.queue_revision = st.session_state.get("queue_revision", 0) + 1

        before.button("← Предыдущий", width="stretch", disabled=position == 0, on_click=move_patient, args=(-1,))
        after.button("Следующий →", width="stretch", disabled=position == len(patients) - 1,
                     on_click=move_patient, args=(1,))

    candidate = filtered[position]
    patient, signal = candidate.patient, candidate.action
    ref = patient_ref(patient)
    details, actions = st.columns([1, 1.14], gap="medium")
    with details.container(key="patient_panel"):
        st.caption(aliases[patient])
        st.subheader(signal.rule)
        st.write(signal.reason)
        st.markdown(f"**Визит № {signal.visit.id} · {day_label(signal.visit.day)}**")
        if signal.service:
            st.write(signal.service)
        if candidate.invitation_approved or candidate.other:
            st.caption(candidate.priority_note)
        if candidate.other:
            st.caption("Другие основания · " + ", ".join(item.rule.lower() for item in candidate.other))
        with st.expander("История визитов"):
            for visit in reversed(groups[patient]):
                st.markdown(f"**{day_label(visit.day)} · визит № {visit.id}**")
                if not visit.documented_services:
                    st.caption("Названия услуг отсутствуют")
                if visit.services:
                    st.dataframe(pd.DataFrame([{
                        "Услуга": item.name or "Название отсутствует", "Сумма, ₽": money(item.amount),
                    } for item in visit.services]), hide_index=True, width="stretch")
        with st.expander("Журнал контактов и сверок"):
            contacts = state.get("contacts", {}).get(ref, [])
            for item in reversed(contacts):
                st.write(f"**{item['outcome']}** · {item['date']} · {item['channel']} · {item['owner']}")
                if item["next_action"]:
                    st.caption(f"Следующее действие · {item['next_action']}")
            checks = state.get("reviews", {}).get(ref, {})
            for visit_id, item in checks.items():
                st.write(f"**{item['outcome']}** · визит № {visit_id} · {item['date']}")
                if item["note"]:
                    st.write(item["note"])
            if not contacts and not checks:
                st.caption("Записей пока нет.")

    with actions.container(key="work_panel"):
        contact_view(candidate, state, records[patient], blocks.get(patient, ""), as_of, workflow_path, cooldown_days)


def contact_view(candidate, state, record, reason, as_of, workflow_path, cooldown_days):
    patient, signal = candidate.patient, candidate.action
    ref = patient_ref(patient)
    key = f"{workflow_path.stem}-{ref}-{signal.visit.id}-{signal.rule}"
    review = candidate.needs_review
    today = date.today()
    verification_key = f"verified-{key}-{as_of}-{signal.threshold}"
    with st.container():
        if review:
            st.subheader("Сверка этапа")
            st.caption(signal.message)
            st.info("Если по итогам сверки нужен следующий визит, выберите «Приглашение уместно». В этой карточке откроется подготовка сообщения пациенту.")
            review_key = f"review-note-{ref}-{signal.visit.id}"
            suggestion_key = f"{review_key}-suggestion"
            try:
                review_client = configured_gigachat_client()
                has_review_ai = review_client.configured
            except GenerationError as exc:
                st.error(str(exc))
                review_client, has_review_ai = None, False
            def apply_suggestion():
                source, edited = st.session_state.pop(suggestion_key)
                if st.session_state[review_key] == source:
                    st.session_state[review_key] = edited
                else:
                    st.session_state.action_feedback = "Заметка уже изменилась. Запросите новую редакцию."

            with st.form(f"review-{ref}-{signal.visit.id}", enter_to_submit=False):
                outcome = st.selectbox("Результат сверки", ("Приглашение уместно", "Этап завершён"), index=None,
                                       placeholder="Выберите после сверки")
                note = st.text_area("Заметка для сотрудника", max_chars=500, height=100, key=review_key)
                st.caption("Для редактирования ГигаЧат получит текст заметки. Уберите из неё ФИО, контакты и другие данные пациента.")
                edit = st.form_submit_button(
                    "Отредактировать с GigaChat", disabled=not has_review_ai,
                    help=None if has_review_ai else "Для редактирования подключите GigaChat.",
                )
                suggestion = st.session_state.get(suggestion_key)
                if suggestion and suggestion[0] == note:
                    st.markdown("**Предложенная редакция**")
                    st.text(suggestion[1])
                    st.form_submit_button("Применить редакцию", on_click=apply_suggestion)
                finish = st.form_submit_button("Завершить сверку", type="primary")
                if edit:
                    st.session_state.pop(suggestion_key, None)
                    try:
                        with st.spinner("Редактирую заметку…"):
                            edited = edit_review_note(candidate, note, review_client)
                    except GenerationError as exc:
                        st.warning(f"Заметка не изменена. {exc}")
                    else:
                        if edited == note.strip():
                            st.info("ГигаЧат не предложил изменений.")
                        else:
                            st.session_state[suggestion_key] = (note, edited)
                            st.rerun()
                if finish:
                    try:
                        confirm_review(patient, signal.visit.id, outcome, note, today, path=workflow_path, rule=signal.rule)
                        st.session_state.pop(suggestion_key, None)
                        st.session_state.action_feedback = (
                            "Приглашение подтверждено. После проверки контакта можно подготовить черновик ниже."
                            if outcome == "Приглашение уместно" else "Этап закрыт. Показано следующее основание, если оно есть."
                        )
                        st.rerun()
                    except (ValueError, OSError) as exc:
                        st.error(str(exc))
        current = record.get("status", STATUSES[0])
        st.subheader("Можно ли связаться?")
        if reason:
            st.warning(reason)
        status = st.selectbox("Статус контакта", STATUSES, index=STATUSES.index(current), key=f"status-{key}")
        if st.button("Сохранить статус", type="primary", key=f"save-status-{key}"):
            try:
                save_patient(patient, status, path=workflow_path)
                st.session_state.action_feedback = "Статус сохранён."
                st.rerun()
            except (ValueError, OSError) as exc:
                st.error(str(exc))
        if review:
            return
        verified = st.checkbox("Сверены возможность контакта, будущая запись, план и получатель",
                               key=verification_key, disabled=bool(reason) or current != "Можно связаться")
    allowed = verified and not reason and current == "Можно связаться"

    with st.container(border=True):
        st.subheader("Черновик сообщения")
        if not allowed:
            st.caption("Станет доступен после подтверждения возможности контакта выше.")
        if candidate.invitation_approved:
            st.caption("Приглашение подтверждено по результату сверки этого визита.")
        channel_col, tone_col = st.columns(2)
        channel = channel_col.selectbox("Канал", tuple(LIMITS), key=f"draft-channel-{key}")
        tone = tone_col.selectbox("Стиль", TONES, key=f"draft-tone-{key}")
        with st.expander("Уточнить условия контакта"):
            st.caption("Укажи только то, что подтверждено в карточке или разговоре с пациентом.")
            options = {
                "situation": st.selectbox("Ситуация", CONTACT_SITUATIONS, key=f"situation-{key}"),
                "reply": st.selectbox("Как продолжить контакт", REPLY_OPTIONS, key=f"reply-{key}"),
                "window": st.selectbox("Какое время можно предложить", VISIT_WINDOWS, key=f"window-{key}"),
            }
        contact_reason = st.text_area(
            "Причина связи", key=f"contact-reason-{key}", height=80, max_chars=CONTACT_REASON_LIMIT,
            disabled=not allowed, placeholder="Например, напомнить о визите после возвращения из отпуска",
            help="Укажите повод без ФИО и контактов. Медицинские подробности будут обобщены до цели визита.",
        ).strip()
        reason_error = ""
        try:
            context = build_context(candidate, channel, tone, contact_reason=contact_reason, **options)
        except GenerationError as exc:
            reason_error = str(exc)
            context = build_context(candidate, channel, tone, **options)
            st.error(reason_error)
        reason_for_message = context.get("contact_reason")
        generalized_reason = reason_for_message == context["purpose"] and reason_for_message != contact_reason
        if generalized_reason:
            st.caption("Повод для сообщения · " + context["purpose"])
        name = contact_name(signal.visit)
        client = None
        try:
            client = configured_gigachat_client()
        except GenerationError as exc:
            st.error(str(exc))
        has_ai = client is not None and client.configured
        editor = f"editor-{key}-{channel}-{tone}-{tuple(options.values())}"
        reason_key = editor + "-generated-reason"
        label = "Создать с GigaChat" if has_ai else "Создать по шаблону"
        if st.button(label, type="primary", disabled=not allowed or bool(reason_error), key=f"ai-{key}"):
            try:
                with st.spinner("Готовлю черновик…"):
                    generated = generate_draft(
                        candidate, channel, tone, client, verified=allowed, name=name,
                        contact_reason=contact_reason, **options,
                    )
                st.session_state[editor] = generated.text
                st.session_state[editor + "-source"] = generated
                st.session_state[reason_key] = contact_reason
            except GenerationError as exc:
                st.error(str(exc))
        st.session_state.setdefault(editor, "")
        text = st.text_area("Текст сообщения", key=editor, height=125, disabled=not allowed)
        st.caption(f"{len(text)} / {LIMITS[channel]} символов")
        source = st.session_state.get(editor + "-source")
        provider, model, original = (source.provider, source.model, source.text) if source else ("Вручную", "", text)
        if text:
            st.caption(f"Источник · {provider}" + (f" · {model}" if model else ""))
        if source and source.fallback_reason:
            st.info(f"{source.fallback_reason}. Подставлен шаблон.")
        if text and source and contact_reason != st.session_state.get(reason_key, ""):
            st.caption("Причина связи изменилась. Можно создать новый черновик или обновить текст вручную.")
        elif source and source.provider == "Шаблон" and contact_reason and not generalized_reason:
            st.caption("Чтобы учесть указанную причину в шаблоне, добавьте её смысл в текст сообщения вручную.")
        if st.button("Сохранить редакцию", disabled=not allowed or not text.strip() or len(text) > LIMITS[channel], key=f"save-draft-{key}"):
            try:
                checked_text = validate_personalized_message(text, name, context)
                if text != original:
                    provider += " + редакция сотрудника"
                save_draft(patient, signal.rule, checked_text, provider, model, channel, PROMPT_VERSION, path=workflow_path)
                state = load_state(workflow_path)
                st.success("Редакция сохранена. Отправку выполните в системе клиники.")
            except (GenerationError, ValueError, OSError) as exc:
                st.error(f"Черновик не сохранён. {exc}")
        with st.expander("История редакций"):
            saved = [item for item in state["drafts"] if item.get("patient_ref") == ref]
            if saved:
                st.dataframe(pd.DataFrame([{
                    "Сохранено": item.get("saved_at"), "Текст": item.get("text"),
                    "Источник": item.get("provider"), "Канал": item.get("channel"),
                } for item in reversed(saved[-20:])]), hide_index=True, width="stretch")
            else:
                st.caption("Сохранённых редакций пока нет.")
        with st.expander("Настройки GigaChat и данные запроса"):
            st.caption(f"Подключён GigaChat · {client.model}" if has_ai else "GigaChat без ключа · доступен шаблон.")
            if not reason_error:
                st.json(context)
            if st.button("Проверить подключение", disabled=not has_ai, key=f"check-{key}"):
                try:
                    connection = client.check_connection()
                    if connection["model_available"]:
                        st.success("Авторизация пройдена, выбранная модель доступна.")
                    else:
                        st.warning("Доступные модели · " + ", ".join(connection["models"]))
                except GenerationError as exc:
                    st.error(str(exc))

    with st.container(border=True):
        st.subheader("Результат контакта")
        if not allowed:
            st.caption("Станет доступен после подтверждения возможности контакта выше.")
        with st.form(f"result-{key}"):
            day_col, channel_col = st.columns(2)
            day = day_col.date_input("Дата контакта", value=today, max_value=today, format="DD.MM.YYYY")
            channel = channel_col.selectbox("Канал контакта", ("Звонок", *LIMITS))
            outcome = st.selectbox("Исход контакта", tuple(CONTACT_OUTCOMES), index=None, placeholder="Выберите исход")
            owner = st.text_input("Ответственный", value=record.get("owner", ""), max_chars=80)
            next_action = st.date_input("Следующее действие", value=None, format="DD.MM.YYYY")
            if st.form_submit_button("Записать результат", disabled=not allowed, type="primary"):
                try:
                    record_contact(patient, day, outcome, channel, owner, next_action,
                                   cooldown=cooldown_days, path=workflow_path)
                    st.session_state.action_feedback = "Результат контакта сохранён в журнале."
                    st.rerun()
                except (ValueError, OSError) as exc:
                    st.error(str(exc))
