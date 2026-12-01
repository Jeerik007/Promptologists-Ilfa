import json
import unittest
from datetime import date

from ilfa.generation import (
    GenerationError, GigaChatClient, LIMITS, TONES, build_context, fallback_text,
    generate_draft, generate_review, patient_name, personalize_message, validate_personalized_message,
)
from ilfa.model import Visit
from ilfa.rules import Candidate, Signal, RULES, INTERNAL_RULES


def candidate(rule):
    visit = Visit(123, date(2025, 1, 1), "иванов иван")
    return Candidate(visit.group_key, Signal(rule, 30, visit, None, 100, "Сверьте план лечения."), ())


class AllRuleGenerationTests(unittest.TestCase):
    def test_generation_and_personalization_for_all_rules(self):
        requests = []
        def transport(url, headers, body):
            payload = json.loads(body)
            requests.append(payload)
            context = json.loads(payload["messages"][1]["content"])
            text = ("Сверьте план и статус этапа в системе клиники."
                    if context.get("task") == "internal_review"
                    else fallback_text(context))
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"text": text})}}]}

        client = GigaChatClient(access_token="test", transport=transport)
        for rule in RULES:
            item = candidate(rule)
            if rule in INTERNAL_RULES:
                result = generate_review(item, client)
                self.assertEqual(result.provider, "GigaChat")
            else:
                for channel in LIMITS:
                    for tone in TONES:
                        context = build_context(item, channel, tone)
                        result = generate_draft(item, channel, tone, client, verified=True)
                        self.assertEqual(result.provider, "GigaChat")
                        text = personalize_message(result.text, patient_name(item.action.visit), context)
                        self.assertIn("Иванов Иван", text)
                        self.assertEqual(validate_personalized_message(text, "Иванов Иван", context), text)
                        self.assertLessEqual(len(text), LIMITS[channel])
                        self.assertIn("Иванов Иван", personalize_message(fallback_text(context), "Иванов Иван", context))
        self.assertNotIn("иванов", json.dumps(requests, ensure_ascii=False).casefold())

    def test_length_check_includes_patient_name(self):
        item = candidate(next(rule for rule in RULES if rule not in INTERNAL_RULES))
        context = build_context(item, "SMS")
        with self.assertRaises(GenerationError):
            personalize_message(fallback_text(context), "Имя " * 50, context)

    def test_ai_validation_retries_actual_transport(self):
        calls = []
        def transport(url, headers, body):
            calls.append(json.loads(body))
            context = json.loads(calls[-1]["messages"][1]["content"])
            text = "Ильфа. Скидка 50% на визит." if len(calls) == 1 else fallback_text(context)
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"text": text})}}]}
        client = GigaChatClient(access_token="test", transport=transport)
        result = generate_draft(candidate(next(rule for rule in RULES if rule not in INTERNAL_RULES)), client=client, verified=True)
        self.assertEqual(result.provider, "GigaChat")
        self.assertEqual(len(calls), 2)
        self.assertNotIn("Скидка", json.dumps(calls[1], ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
