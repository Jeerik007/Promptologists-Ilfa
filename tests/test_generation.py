import json
import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from urllib.error import HTTPError

from ilfa.generation import (
    GigaChatClient, GenerationError, build_context, contact_name, edit_review_note, generate_draft, validate_message,
)
from ilfa.model import Service, Visit
from ilfa.rules import Candidate, Signal, IMPLANT, RETURN, REVIEW


def candidate(rule=RETURN):
    visit=Visit(773,date(2025,1,1),"Секретная Фамилия",[Service("Уникальная услуга врача",Decimal(99000))])
    return Candidate(visit.patient,Signal(rule,90,visit,visit.services[0].name,400,"Текст шаблона"),())


SAFE="Здравствуйте! Это клиника «Ильфа». Подобрать удобное время повторного визита?"


class GenerationTests(unittest.TestCase):
    def test_edit_review_note_sends_only_entered_note_and_preserves_numbers(self):
        source = "пациент пока не решил перезвонить 10.12"
        edited = "Пациент пока не принял решение. Перезвонить 10.12."
        requests = []

        def transport(url, headers, body):
            payload = json.loads(body)
            requests.append(json.loads(payload["messages"][1]["content"]))
            text = edited.replace("10.12", "12.12") if len(requests) == 1 else edited
            return {"choices": [{"finish_reason": "stop", "message": {"content": text}}]}

        client = GigaChatClient(access_token="test", transport=transport)
        self.assertEqual(edit_review_note(candidate(REVIEW), source, client), edited)
        self.assertEqual(requests[0], {"task": "edit_review_note", "note": source, "max_chars": 500})
        self.assertEqual(requests[1]["note"], source)
        self.assertNotIn("12.12", str(requests[1]))

    def test_edit_review_note_blocks_known_identifiers_before_sending(self):
        def transport(*args):
            self.fail("A note with identifying data reached the provider")

        client = GigaChatClient(access_token="test", transport=transport)
        for note in ("", "Пациент Секретная Фамилия", "Телефон +7 (900) 000-00-00", "Карта № 123"):
            with self.subTest(note=note), self.assertRaises(GenerationError):
                edit_review_note(candidate(REVIEW), note, client)

    def test_completed_review_accepts_plain_text_and_legacy_json_without_a_placeholder_greeting(self):
        reviewed = replace(candidate(REVIEW), invitation_approved=True)
        reviewed = replace(reviewed, action=replace(reviewed.action, visit=replace(
            reviewed.action.visit, patient="фамилия 778 имя 778"
        )))
        message = "Здравствуйте! Это клиника «Ильфа». Хотите подобрать время для следующего визита?"
        wrapped = json.dumps({"text": message}, ensure_ascii=False)
        for content in (message, wrapped, "```json\n" + wrapped + "\n```"):
            with self.subTest(content=content):
                def transport(url, headers, body):
                    payload = json.loads(body)
                    self.assertEqual(payload["response_format"], {"type": "text"})
                    self.assertNotIn("778", str(payload))
                    return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}

                client = GigaChatClient(access_token="test", transport=transport)
                result = generate_draft(reviewed, tone="Тёплый", client=client, verified=True,
                                        name=contact_name(reviewed.action.visit))
                self.assertEqual((result.provider, result.text), ("GigaChat", message))

    def test_completed_review_with_morning_and_undecided_patient_adds_clinic_locally(self):
        reviewed = replace(candidate(REVIEW), invitation_approved=True)
        body = "Если вам будет удобно, с радостью подберём время для следующего визита утром."
        requests = []

        def transport(url, headers, raw):
            payload = json.loads(raw)
            instructions, request = (item["content"] for item in payload["messages"])
            self.assertIn("без приветствия и названия клиники", instructions)
            requests.append(json.loads(request))
            return {"choices": [{"finish_reason": "stop", "message": {"content": "Доброе утро! " + body}}]}

        client = GigaChatClient(access_token="test", transport=transport)
        result = generate_draft(
            reviewed, tone="Тёплый", window="Утро", situation="Пациент пока не решил", client=client, verified=True,
        )
        self.assertEqual(result.provider, "GigaChat")
        self.assertEqual(result.text, "Здравствуйте! Это клиника «Ильфа». " + body)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["visit_window"], "утром")
        self.assertLess(requests[0]["max_chars"], 450)
        self.assertEqual(validate_message(result.text, build_context(
            reviewed, tone="Тёплый", window="Утро", situation="Пациент пока не решил",
        )), result.text)

    def test_completed_review_requests_specific_visit_when_draft_is_incomplete(self):
        reviewed = replace(candidate(REVIEW), invitation_approved=True)
        body = "Если вам будет удобно, подберём время для следующего визита утром."
        for invalid in (
            "Если хотите, утром подберём удобное время.",
            "Здравствуйте! Это клиника «Ромашка». " + body,
        ):
            with self.subTest(invalid=invalid):
                requests = []

                def transport(url, headers, raw):
                    context = json.loads(json.loads(raw)["messages"][1]["content"])
                    requests.append(context)
                    self.assertNotIn(invalid, str(context))
                    return {"choices": [{"finish_reason": "stop", "message": {
                        "content": invalid if len(requests) == 1 else body,
                    }}]}

                client = GigaChatClient(access_token="test", transport=transport)
                result = generate_draft(
                    reviewed, tone="Тёплый", window="Утро", situation="Пациент пока не решил",
                    client=client, verified=True,
                )
                self.assertEqual(result.provider, "GigaChat")
                self.assertEqual(result.text, "Здравствуйте! Это клиника «Ильфа». " + body)
                self.assertEqual(len(requests), 2)
                self.assertIn("«следующий визит»", requests[1]["revision"])
                self.assertEqual(requests[1]["visit_window"], "утром")

    def test_v2_uses_text_parts_in_request_and_response(self):
        def transport(url, headers, body):
            payload = json.loads(body)
            self.assertTrue(url.endswith("/v2/chat/completions"))
            self.assertEqual(payload["model_options"]["response_format"], {"type": "text"})
            self.assertEqual(json.loads(payload["messages"][1]["content"][0]["text"])["clinic"], "Ильфа")
            return {"finish_reason": "stop", "messages": [
                {"role": "assistant", "content": [{"text": SAFE[:20]}, {"text": SAFE[20:]}]}
            ]}

        model = GigaChatClient(access_token="test", base_url="https://api.giga.chat/v2", transport=transport)
        self.assertEqual(model.generate(build_context(candidate())), SAFE)

    def test_invalid_format_retries_once_but_refusal_stops(self):
        responses = [{"choices": [{"finish_reason": "stop", "message": {"content": "{uncLOSED"}}]},
                     {"choices": [{"finish_reason": "stop", "message": {"content": SAFE}}]}]
        payloads = []

        def transport(url, headers, body):
            payloads.append(json.loads(body))
            return responses.pop(0)

        client = GigaChatClient(access_token="test", transport=transport)
        self.assertEqual(generate_draft(candidate(), client=client, verified=True).provider, "GigaChat")
        self.assertEqual(len(payloads), 2)
        self.assertNotIn("uncLOSED", str(payloads[1]))
        for reason, message in (("length", {"content": SAFE}), ("stop", {"content": SAFE, "refusal": "test"})):
            payloads.clear()
            responses.append({"choices": [{"finish_reason": reason, "message": message}]})
            self.assertEqual(generate_draft(candidate(), client=client, verified=True).provider, "Шаблон")
            self.assertEqual(len(payloads), 1)

    def test_only_allowlisted_context_leaves_application(self):
        requests=[]
        def transport(url,headers,body):
            requests.append((url,headers,json.loads(body)))
            return {"choices":[{"finish_reason":"stop","message":{"content":json.dumps({"text":SAFE})}}]}
        client=GigaChatClient(access_token="test-token",transport=transport)
        result=generate_draft(candidate(),client=client,verified=True)
        self.assertEqual(result.provider,"GigaChat")
        payload=json.dumps(requests,ensure_ascii=False)
        for secret in ("Секретная","Фамилия","773","99000","Уникальная","2025-01-01"):
            self.assertNotIn(secret,payload)

    def test_rule_reason_and_confirmed_draft_conditions_reach_gigachat(self):
        message = "Клиника «Ильфа». Подберём время контрольного визита утром. Напишите здесь, когда вам удобно."

        def transport(url, headers, body):
            payload = json.loads(body)
            instructions, request = (item["content"] for item in payload["messages"])
            context = json.loads(request)
            self.assertIn("Опирайся на selection_reason и purpose", instructions)
            self.assertEqual(context["selection_reason"], "приглашение на контрольный визит")
            self.assertEqual(context["visit_window"], "утром")
            self.assertEqual(context["reply_preference"], "Продолжить в переписке")
            self.assertEqual(context["tone"], "Тёплый")
            self.assertNotIn("Секретная Фамилия", request)
            return {"choices": [{"finish_reason": "stop", "message": {"content": message}}]}

        result = generate_draft(
            candidate(IMPLANT), client=GigaChatClient(access_token="test", transport=transport), verified=True,
            tone="Тёплый", window="Утро", reply="Продолжить в переписке",
        )
        self.assertEqual((result.provider, result.text), ("GigaChat", message))

    def test_rule_retries_generic_draft_that_misses_visit_type(self):
        accepted = "Здравствуйте! Это клиника «Ильфа». Подберём удобное время для контрольного визита?"
        requests = []

        def transport(url, headers, body):
            context = json.loads(json.loads(body)["messages"][1]["content"])
            requests.append(context)
            text = SAFE if len(requests) == 1 else accepted
            return {"choices": [{"finish_reason": "stop", "message": {"content": text}}]}

        client = GigaChatClient(access_token="test", transport=transport)
        result = generate_draft(candidate(IMPLANT), client=client, verified=True)
        self.assertEqual((result.provider, result.text), ("GigaChat", accepted))
        self.assertEqual(len(requests), 2)
        self.assertIn("revision", requests[1])

    def test_alternative_retries_similar_draft_without_sending_employee_text(self):
        previous = "Здравствуйте! Это клиника «Ильфа». Хотите согласовать время для повторного визита?"
        alternate = "Добрый день! Клиника «Ильфа» поможет подобрать удобное время визита. Вам это актуально?"
        requests = []

        def transport(url, headers, body):
            payload = json.loads(body)
            self.assertNotIn(previous, str(payload))
            context = json.loads(payload["messages"][1]["content"])
            self.assertTrue(context["alternative"])
            self.assertEqual(context["selection_reason"], "приглашение после первого обращения")
            requests.append(context)
            text = previous.replace("Здравствуйте!", "Здравствуйте.") if len(requests) == 1 else alternate
            return {"choices": [{"finish_reason": "stop", "message": {"content": text}}]}

        client = GigaChatClient(access_token="test", transport=transport)
        result = generate_draft(candidate(), client=client, verified=True, alternative_to=previous)
        self.assertEqual((result.provider, result.text), ("GigaChat", alternate))
        self.assertEqual(len(requests), 2)
        self.assertIn("revision", requests[1])

    def test_internal_checks_and_unverified_contacts_never_reach_provider(self):
        with self.assertRaises(GenerationError): generate_draft(candidate(),verified=False)
        with self.assertRaises(GenerationError): build_context(candidate(REVIEW))

    def test_bad_contents_schema_truncation_and_http_use_fallback(self):
        answers=[{"choices":[{"finish_reason":"length","message":{"content":"{}"}}]},
                 {"choices":[{"finish_reason":"stop","message":{"content":json.dumps({"text":"Скидка 50%"})}}]},
                 {"choices":[{"finish_reason":"stop","message":{"content":json.dumps({"text":SAFE,"extra":True})}}]},
                 {"error":"bad"}]
        for answer in answers:
            client=GigaChatClient(access_token="x",transport=lambda *a:answer)
            result=generate_draft(candidate(),client=client,verified=True)
            self.assertEqual(result.provider,"Шаблон")
            self.assertTrue(result.fallback_reason)
        def failed(*args): raise HTTPError("https://test",429,"quota",{},None)
        result=generate_draft(candidate(),client=GigaChatClient(access_token="x",transport=failed),verified=True)
        self.assertIn("429",result.fallback_reason)

    def test_oauth_token_is_cached_and_expired_401_refreshes_once(self):
        calls=[]
        def transport(url,headers,body):
            calls.append(url)
            if url.endswith("oauth"):
                return {"access_token":"new","expires_at":9999999999999}
            if headers["Authorization"]=="Bearer old":
                raise HTTPError(url,401,"expired",{},None)
            return {"choices":[{"finish_reason":"stop","message":{"content":json.dumps({"text":SAFE})}}]}
        client=GigaChatClient(credentials="test",access_token="old",transport=transport)
        self.assertEqual(client.generate(build_context(candidate())),SAFE)
        self.assertEqual(client.generate(build_context(candidate())),SAFE)
        self.assertEqual(sum(u.endswith("oauth") for u in calls),1)

    def test_sms_limits_and_unsafe_text(self):
        context=build_context(candidate(),"SMS")
        for text in ("Ильфа "*40,"Ильфа: у вас кариес. Запишитесь.","Ильфа: визит https://bad.test", ""):
            with self.assertRaises(GenerationError): validate_message(text,context)
        self.assertEqual(validate_message(SAFE,context),SAFE)

    def test_tls_cannot_be_silently_disabled(self):
        with self.assertRaises(GenerationError): GigaChatClient(base_url="http://untrusted")


if __name__=="__main__": unittest.main()
