"""Blind, sequential review of drafts on the same input."""
from time import perf_counter

import streamlit as st

from ilfa.draft_experiment import experiment_rows, export_trials, new_trial, save_trial
from ilfa.generation import GenerationError, generate_draft, validate_message


def experiment_view(candidate, client, context, options, allowed, workflow_path, key):
    with st.expander("Эксперимент · сравнить два черновика"):
        st.caption("Покажем два текста по очереди в случайном порядке. Источники откроются после оценки.")
        state_key = f"experiment-{key}"
        trial = st.session_state.get(state_key)
        if st.button("Подготовить пару", disabled=not allowed or client is None or not client.configured,
                     key=f"compare-start-{key}"):
            try:
                with st.spinner("Готовлю сравнение…"):
                    result, variants = new_trial(candidate.action.rule, context, lambda: generate_draft(
                        candidate, context["channel"], context["tone"], client, verified=allowed, **options
                    ))
                save_trial(workflow_path, result)
            except (GenerationError, ValueError, OSError) as exc:
                st.error(f"Сравнение не запущено. {exc}")
            else:
                trial = {"result": result, "variants": variants, "context": context, "reviews": [],
                         "opened": None}
                st.session_state[state_key] = trial
        if trial:
            if trial["context"] != context:
                st.caption("Сравнение использует параметры, выбранные при подготовке пары.")
            if trial["result"]["status"] == "fallback":
                st.info("ГигаЧат не вернул подходящий черновик. Попытка записана в выгрузку как переход на шаблон.")
            elif allowed:
                review_trial(trial, workflow_path)

        try:
            rows = experiment_rows(workflow_path)
        except (ValueError, OSError) as exc:
            st.error(str(exc))
        else:
            if rows:
                st.download_button("Скачать результаты сравнения (CSV)", data=export_trials(rows),
                                   file_name="ilfa-draft-comparison.csv", mime="text/csv", key=f"compare-export-{key}")


def review_trial(trial, path):
    result = trial["result"]
    variants = trial["variants"]
    reviews = trial["reviews"]
    trial_id = result["id"]
    labels = ("A", "B")
    index = len(reviews)
    if index < len(variants):
        label = labels[index]
        if trial["opened"] is None:
            if st.button(f"Открыть вариант {label}", key=f"compare-open-{trial_id}-{label}"):
                trial["opened"] = perf_counter()
            else:
                return
        source, original = variants[index]
        with st.form(f"compare-form-{trial_id}-{label}"):
            edited = st.text_area(f"Вариант {label}", value=original, height=125)
            review = st.radio("Готовность", ("Готов", "Нужна правка", "Не подходит"), index=None)
            error = st.checkbox("Есть ошибка в фактах или условиях контакта")
            if st.form_submit_button("Завершить оценку"):
                if review is None:
                    st.error("Выберите оценку готовности.")
                    return
                if error and review == "Готов":
                    st.error("Исправьте ошибку и выберите «Нужна правка» или отметьте, что текст не подходит.")
                    return
                if review == "Готов" and edited.strip() != original:
                    st.error("Если вы отредактировали вариант, выберите «Нужна правка».")
                    return
                if review == "Нужна правка":
                    try:
                        normalized = validate_message(edited, trial["context"])
                        if normalized == original:
                            raise GenerationError("Внесите правку в текст.")
                    except GenerationError as exc:
                        st.error(str(exc))
                        return
                prefix = "ai" if source == "GigaChat" else "template"
                reviews.append({
                    f"{prefix}_review": review, f"{prefix}_fact_error": error,
                    f"{prefix}_review_seconds": round(perf_counter() - trial["opened"], 1),
                })
                trial["opened"] = None
                st.rerun()
        return

    if result["status"] != "reviewed":
        st.write("**Вариант A**", variants[0][1])
        st.write("**Вариант B**", variants[1][1])
        choice = st.radio("Какой вариант был ближе к готовому?", (*labels, "Равноценны", "Ни один"),
                          index=None, key=f"compare-choice-{trial_id}")
        if st.button("Сохранить оценку и открыть источники", disabled=choice is None, key=f"compare-save-{trial_id}"):
            preferred = variants[labels.index(choice)][0] if choice in labels else choice
            order = " / ".join(source for source, _ in variants)
            completed = {**result, **reviews[0], **reviews[1], "status": "reviewed",
                         "preferred": preferred, "order": order}
            try:
                save_trial(path, completed)
            except (ValueError, OSError) as exc:
                st.error(str(exc))
            else:
                trial["result"] = completed
    if trial["result"]["status"] == "reviewed":
        st.success(f"Оценка сохранена. A — {variants[0][0]}, B — {variants[1][0]}.")
