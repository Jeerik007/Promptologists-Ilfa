import unittest
from datetime import date
from urllib.error import HTTPError

from ilfa.generation import (
    GigaChatClient, LIMITS, TONES, build_context, fallback_text, generate_draft,
    generate_review, personalize_message, validate_personalized_message,
)
from ilfa.model import Visit
from ilfa.rules import (
    Candidate, Signal, RULES, INTERNAL_RULES, IMPLANT, ORTHO, HYGIENE, REGULAR, RETURN,
    REVIEW, HISTORY_REVIEW,
)


def candidate(rule):
    visit = Visit(123, date(2025, 1, 1), "иванов иван")
    note = {
        REVIEW: "Сверьте план и статус лечения в клинической системе.",
        HISTORY_REVIEW: "Сверьте завершённость более раннего этапа по зубу и плану лечения.",
    }.get(rule, "")
    return Candidate(visit.patient, Signal(rule, 30, visit, None, 100, note), ())


class RuleTemplateTests(unittest.TestCase):
    def test_message_template_per_rule_channel_and_tone(self):
        expected = {
            IMPLANT: "контрольного визита",
            ORTHO: "планового визита",
            HYGIENE: "профилактического визита",
            REGULAR: "следующего визита",
            RETURN: "повторного визита",
        }
        self.assertEqual(set(expected), set(RULES) - set(INTERNAL_RULES))
        for rule, wording in expected.items():
            for channel in LIMITS:
                for tone in TONES:
                    with self.subTest(rule=rule, channel=channel, tone=tone):
                        context = build_context(candidate(rule), channel, tone)
                        template = fallback_text(context)
                        self.assertIn(wording, template)
                        personalized = personalize_message(template, "Иванов Иван", context)
                        self.assertEqual(validate_personalized_message(personalized, "Иванов Иван", context), personalized)
                        self.assertLessEqual(len(personalized), LIMITS[channel])

    def test_provider_failure_uses_the_template_for_each_rule(self):
        def failed(*args):
            raise HTTPError("https://example.test", 503, "unavailable", {}, None)

        client = GigaChatClient(access_token="test", transport=failed)
        for rule in RULES:
            with self.subTest(rule=rule):
                item = candidate(rule)
                if rule in INTERNAL_RULES:
                    result = generate_review(item, client)
                    self.assertEqual(result.text, item.action.message)
                else:
                    result = generate_draft(item, "SMS", "Краткий", client, verified=True)
                    self.assertEqual(result.text, fallback_text(build_context(item, "SMS", "Краткий")))
                self.assertEqual(result.provider, "Шаблон")


if __name__ == "__main__":
    unittest.main()
