import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook

from ilfa.generation import GenerationError, build_context, generate_draft, validate_message
from ilfa.importer import read_xlsx
from ilfa.model import Service, Visit
from ilfa.pilot import active_members, save_pilot, save_result, summarize
from ilfa.rules import HISTORY_REVIEW, INTERNAL_RULES, REVIEW, contact_queue, group_visits
from ilfa.storage import import_visits, read_visits
from ilfa.workflow import blocked_reason, confirm_review, load_state, patient_ref, record_contact, review_decisions, save_patient


class ReleaseWorkflowTests(unittest.TestCase):
    def test_id_enrichment_separates_same_name_and_rejects_conflicting_identity(self):
        day = date(2025, 3, 1)
        with TemporaryDirectory() as folder:
            base = Path(folder) / "visits.duckdb"
            workbook_path = Path(folder) / "visits.xlsx"
            import_visits(base, [Visit(1, day, "иванов иван", [Service("Осмотр", None)])])
            workbook = Workbook()
            workbook.active.append(("№", "Дата визита", "Фамилия", "Имя", "Наименование", "Сумма", "ID пациента"))
            workbook.active.append((1, day, "Иванов", "Иван", "Осмотр", None, "0001"))
            workbook.active.append((2, day, "Иванов", "Иван", "Осмотр", None, "0002"))
            workbook.save(workbook_path)
            self.assertEqual(import_visits(base, read_xlsx(workbook_path)), (1, 1))
            self.assertEqual(set(group_visits(read_visits(base))), {"id:0001", "id:0002"})
            conflict = Visit(1, day, "иванов иван", [Service("Осмотр", None)], patient_id="0003")
            with self.assertRaises(ValueError):
                import_visits(base, [conflict])
            self.assertEqual(set(group_visits(read_visits(base))), {"id:0001", "id:0002"})

    def test_closing_current_review_promotes_next_open_signal(self):
        now = date(2025, 8, 1)
        visits = [
            Visit(1, now - timedelta(days=230), "A", [Service("Временная пломба", None)]),
            Visit(2, now - timedelta(days=190), "A", [Service("Временная коронка", None)]),
            Visit(3, now - timedelta(days=190), "A", [Service("Осмотр", None)]),
        ]
        groups = group_visits(visits)
        initial, = contact_queue(groups, now, 90, history_review=True)
        after, = contact_queue(groups, now, 90, history_review=True, closed_reviews={"A": {2}})
        self.assertIn(initial.action.rule, INTERNAL_RULES)
        self.assertEqual((initial.action.visit.id, after.action.visit.id), (2, 1))

    def test_review_approval_keeps_the_same_visit_until_contact(self):
        today = date.today()
        for rule in (REVIEW, HISTORY_REVIEW):
            with self.subTest(rule=rule), TemporaryDirectory() as folder:
                path = Path(folder) / "workflow.json"
                history = [Visit(1, today - timedelta(days=70), "A", [Service("Временная пломба", None)])]
                if rule == HISTORY_REVIEW:
                    history.append(Visit(2, today - timedelta(days=5), "A", [Service("Осмотр", None)]))
                groups = group_visits(history)
                pending, = contact_queue(groups, today, 90, history_review=True)
                self.assertEqual(pending.action.rule, rule)
                self.assertTrue(pending.needs_review)
                with self.assertRaises(GenerationError):
                    build_context(pending)

                confirm_review("A", 1, "Этап завершён", "", today, path, rule=rule)
                closed, approvals = review_decisions(load_state(path), "A", history, today)
                self.assertEqual((closed, approvals), ({1}, {}))
                self.assertEqual(contact_queue(groups, today, 90, history_review=True, closed_reviews={"A": closed}), [])

                confirm_review("A", 1, "Приглашение уместно", "", today, path, rule=rule)
                closed, approvals = review_decisions(load_state(path), "A", history, today)
                invited, = contact_queue(groups, today, 90, history_review=True,
                                         closed_reviews={"A": closed}, approved_reviews={"A": approvals})
                self.assertEqual((invited.action.visit.id, invited.action.rule), (1, rule))
                self.assertTrue(invited.invitation_approved)
                self.assertFalse(invited.needs_review)
                self.assertIn("следующий визит", build_context(invited)["purpose"])

                save_patient("A", "Можно связаться", path=path)
                record_contact("A", today, "Связались", "Мессенджер", "Администратор", None,
                               path=path, cooldown=30)
                self.assertEqual(review_decisions(load_state(path), "A", history, today), ({1}, {}))

    def test_callback_holds_contact_until_scheduled_day_and_persists_owner(self):
        today = date.today()
        day, next_day = today - timedelta(days=3), today - timedelta(days=1)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "workflow.json"
            save_patient("A", "Можно связаться", path=path)
            record_contact("A", day, "Попросил перезвонить", "Звонок", "Администратор", next_day,
                           cooldown=30, path=path)
            state = load_state(path)
            ref = patient_ref("A")
            self.assertIn("Следующее действие", blocked_reason(state["patients"][ref], day))
            self.assertEqual(blocked_reason(state["patients"][ref], next_day), "")
            self.assertEqual(state["contacts"][ref][0]["owner"], "Администратор")
            with self.assertRaises(ValueError):
                record_contact("A", day, "Попросил перезвонить", "Звонок", "Администратор", next_day,
                               cooldown=30, path=path)
            self.assertEqual(len(load_state(path)["contacts"][ref]), 1)

    def test_contact_uses_actual_day_for_the_journal_and_cooldown(self):
        today = date.today()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "workflow.json"
            save_patient("A", "Можно связаться", path=path)
            details = ("Связались", "Мессенджер", "Администратор", None)
            with self.assertRaisesRegex(ValueError, "позже сегодняшней"):
                record_contact("A", today + timedelta(days=1), *details, path=path, cooldown=30)
            record_contact("A", today - timedelta(days=30), *details, path=path, cooldown=30)
            with self.assertRaisesRegex(ValueError, "статус и паузу"):
                record_contact("A", today - timedelta(days=1), *details, path=path, cooldown=30)
            record_contact("A", today, *details, path=path, cooldown=30)
            state = load_state(path)
            self.assertEqual(state["contacts"][patient_ref("A")][-1]["date"], today.isoformat())
            self.assertTrue(blocked_reason(state["patients"][patient_ref("A")], today))

    def test_pilot_keeps_original_denominators_and_blocks_overlapping_cohort_after_id_upgrade(self):
        start = date.today() - timedelta(days=63)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "workflow.json"
            save_pilot("Тест", start, {"A": "Контакт", "B": "Контроль"}, {"A": 1, "B": 2}, path)
            with self.assertRaises(ValueError):
                save_pilot("Повтор", start, {"id:1": "Контроль", "C": "Контакт"}, {"id:1": 1, "C": 3}, path)
            state = load_state(path)
            pilot_id, = state["pilots"]
            _, by_visit = active_members(state, start)
            self.assertEqual(by_visit[2]["arm"], "Контроль")
            save_result(pilot_id, patient_ref("A"), "Визит состоялся", start + timedelta(days=8), path)
            with self.assertRaises(ValueError):
                save_result(pilot_id, patient_ref("B"), "Визита не было", start + timedelta(days=59), path)
            partial = summarize(load_state(path)["pilots"][pilot_id])
            self.assertEqual(partial["Контроль"], {"assigned": 1, "checked": 0, "returned": 0})
            save_result(pilot_id, patient_ref("B"), "Визита не было", start + timedelta(days=60), path)
            complete = summarize(load_state(path)["pilots"][pilot_id])
            self.assertEqual(complete["Контроль"], {"assigned": 1, "checked": 1, "returned": 0})

    def test_ai_retry_does_not_echo_rejected_text(self):
        now = date.today()
        visit = Visit(752, now - timedelta(days=200), "A", [Service("Осмотр", None)])
        candidate, = contact_queue(group_visits([visit]), now, 90)
        rejected = "Клиника «Ильфа». Вам назначена операция."
        accepted = "Клиника «Ильфа». Подобрать время повторного визита?"

        class Client:
            configured = True
            model = "test"
            requests = []

            def generate(self, context):
                self.requests.append(context)
                return rejected if len(self.requests) == 1 else accepted

        client = Client()
        generated = generate_draft(candidate, client=client, verified=True)
        self.assertEqual((generated.provider, generated.text), ("GigaChat", accepted))
        self.assertEqual(len(client.requests), 2)
        self.assertNotIn(rejected, str(client.requests))
        with self.assertRaises(GenerationError):
            validate_message("Клиника «Ильфа». Вы записаны на визит.", build_context(candidate))
