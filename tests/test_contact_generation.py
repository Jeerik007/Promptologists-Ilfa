import unittest
from dataclasses import replace
from itertools import product

from ilfa.generation import (
    CONTACT_SITUATIONS, LIMITS, REPLY_OPTIONS, TONES, VISIT_WINDOWS, GenerationError,
    build_context, fallback_text, generate_draft, validate_message,
)
from ilfa.rules import INTERNAL_RULES, RULES, RETURN
from test_rule_templates import candidate


class ContactGenerationTests(unittest.TestCase):
    def test_all_confirmed_contexts_have_a_valid_fallback(self):
        outbound = [rule for rule in RULES if rule not in INTERNAL_RULES]
        candidates = [candidate(rule) for rule in outbound]
        candidates.extend(replace(candidate(rule), invitation_approved=True) for rule in INTERNAL_RULES)
        for item, channel, tone, reply, window, situation in product(
            candidates, LIMITS, TONES, REPLY_OPTIONS, VISIT_WINDOWS, CONTACT_SITUATIONS
        ):
            with self.subTest(rule=item.action.rule, channel=channel, tone=tone, reply=reply, window=window, situation=situation):
                context = build_context(item, channel, tone, reply=reply, window=window, situation=situation)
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

