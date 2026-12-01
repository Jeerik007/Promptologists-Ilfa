import csv
import io
import unittest
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from ilfa.draft_experiment import experiment_rows, export_trials, new_trial, save_trial
from ilfa.generation import (
    CONTACT_SITUATIONS, LIMITS, REPLY_OPTIONS, TONES, VISIT_WINDOWS, Draft, GenerationError,
    build_context, fallback_text, generate_draft, validate_message,
)
from ilfa.rules import INTERNAL_RULES, RULES, RETURN
from test_rule_templates import candidate


class DraftExperimentTests(unittest.TestCase):
    def test_all_confirmed_contexts_have_a_valid_fallback(self):
        outbound = [rule for rule in RULES if rule not in INTERNAL_RULES]
        for rule, channel, tone, reply, window, situation in product(
            outbound, LIMITS, TONES, REPLY_OPTIONS, VISIT_WINDOWS, CONTACT_SITUATIONS
        ):
            with self.subTest(rule=rule, channel=channel, tone=tone, reply=reply, window=window, situation=situation):
                context = build_context(candidate(rule), channel, tone, reply=reply, window=window, situation=situation)
                self.assertEqual(validate_message(fallback_text(context), context), fallback_text(context))

    def test_retry_keeps_confirmed_inputs_and_name_stays_local(self):
        item = candidate(RETURN)
        options = dict(reply=REPLY_OPTIONS[2], window=VISIT_WINDOWS[2], situation=CONTACT_SITUATIONS[1])
        first = "Здравствуйте! Это клиника «Ильфа». Хотите записаться?"
        second = ("Здравствуйте! Это клиника «Ильфа». Напоминаем про повторный визит "
                  "во второй половине дня. Можно вам позвонить?")

        class Client:
            configured = True
            model = "test"

            def __init__(self):
                self.inputs = []

            def generate(self, context):
                self.inputs.append(context)
                return first if len(self.inputs) == 1 else second

        client = Client()
        draft = generate_draft(item, client=client, verified=True, name="Иванов Иван", **options)
        self.assertEqual("GigaChat", draft.provider)
        self.assertIn("Иванов Иван", draft.text)
        self.assertNotIn("Иванов", str(client.inputs))
        self.assertEqual(
            client.inputs[0], {key: value for key, value in client.inputs[1].items() if key != "revision"}
        )
        with self.assertRaises(GenerationError):
            validate_message(second.replace("Можно вам позвонить?", "Напишите здесь."), client.inputs[0])

    def test_failed_calls_and_unfinished_trials_are_distinct_in_export(self):
        item = candidate(RETURN)
        context = build_context(item)
        fallback, failed_variants = new_trial(RETURN, context, lambda: Draft("текст", "Шаблон", "", "Ошибка"))
        generated, variants = new_trial(RETURN, context, lambda: Draft("черновик ИИ", "GigaChat", "test"))
        self.assertEqual(failed_variants, [])
        self.assertEqual({source for source, _ in variants}, {"Шаблон", "GigaChat"})
        with TemporaryDirectory() as folder:
            path = Path(folder) / "workflow.json"
            save_trial(path, fallback)
            save_trial(path, generated)
            rows = list(csv.DictReader(io.StringIO(export_trials(experiment_rows(path)).decode("utf-8-sig"))))
            self.assertEqual([(r["status"], r["order"]) for r in rows], [("fallback", ""), ("generated", "")])
            save_trial(path, {**generated, "status": "reviewed", "preferred": "GigaChat", "order": "GigaChat / Шаблон"})
            updated = experiment_rows(path)
            self.assertEqual([r["status"] for r in updated], ["fallback", "reviewed"])
            exported = export_trials(updated).decode("utf-8-sig")
            for value in ("черновик ИИ", "иванов", "patient_ref"):
                self.assertNotIn(value, exported)
