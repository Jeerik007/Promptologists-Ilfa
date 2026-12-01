"""Persist anonymous measurements for a template/GigaChat comparison."""
import csv
import io
from datetime import datetime, timezone
from pathlib import Path
from secrets import randbelow
from time import perf_counter
from uuid import uuid4

from ilfa.generation import PROMPT_VERSION, fallback_text
from ilfa.workflow import edit_workflow, load_state


def new_trial(rule, context, generate):
    started = perf_counter()
    template = fallback_text(context)
    template_seconds = round(perf_counter() - started, 3)
    started = perf_counter()
    draft = generate()
    ai_seconds = round(perf_counter() - started, 3)
    result = {
        "id": uuid4().hex,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "rule": rule, "channel": context["channel"], "tone": context["tone"],
        "reply": context.get("reply_preference", ""),
        "window": context.get("visit_window", ""),
        "situation": context.get("situation", ""),
        "prompt_version": PROMPT_VERSION,
        "model": draft.model,
        "template_generation_seconds": template_seconds,
        "ai_generation_seconds": ai_seconds,
        "status": "generated" if draft.provider == "GigaChat" else "fallback",
    }
    if result["status"] == "fallback":
        return result, []
    variants = [("Шаблон", template), ("GigaChat", draft.text)]
    if randbelow(2):
        variants.reverse()
    return result, variants


def save_trial(path: Path, result: dict):
    with edit_workflow(path) as state:
        rows = state.setdefault("draft_experiment", {})
        rows[result["id"]] = dict(result)


def experiment_rows(path: Path):
    return list(load_state(path).get("draft_experiment", {}).values())


def export_trials(rows):
    columns = [
        "id", "created_at", "rule", "channel", "tone", "reply", "window", "situation",
        "model", "prompt_version", "status", "order", "preferred",
        "template_generation_seconds", "ai_generation_seconds",
        "template_review_seconds", "ai_review_seconds",
        "template_review", "ai_review", "template_fact_error", "ai_fact_error",
    ]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        # Model IDs come from configuration. Treat formula-like cells as literal text.
        writer.writerow({key: "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r"))
                         else value for key, value in row.items()})
    return output.getvalue().encode("utf-8-sig")
