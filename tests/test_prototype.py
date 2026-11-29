import unittest
from importlib.util import find_spec
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from ilfa.analysis import analyze, assign_pilot, project_effect
from ilfa.demo import DEMO_DATE, demo_visits
from ilfa.model import Service, Visit
from ilfa.rules import IMPLANT, RETURN, REVIEW, calibration, contact_queue, group_visits


class PrototypeTests(unittest.TestCase):
    @unittest.skipUnless(find_spec("duckdb"), "Нужен установленный duckdb для проверки хранения")
    def test_reimport_preserves_a_multiline_visit_and_empty_card(self):
        from ilfa.storage import import_visits, read_visits
        with TemporaryDirectory() as directory:
            db = Path(directory) / "test.duckdb"
            visits = demo_visits()
            self.assertEqual(import_visits(db, visits), (17, 0))
            self.assertEqual(import_visits(db, visits), (0, 17))
            loaded = {v.id: v for v in read_visits(db)}
            self.assertEqual(len(loaded), 17)
            self.assertEqual(loaded[101].services, visits[0].services)
            self.assertEqual(loaded[101].revenue, Decimal(29_800))
            self.assertEqual(loaded[501].services, [])
            self.assertIsNone(loaded[501].revenue)

    @unittest.skipUnless(find_spec("duckdb"), "Нужен установленный duckdb для проверки хранения")
    def test_conflict_does_not_write_part_of_the_batch(self):
        from ilfa.storage import import_visits, read_visits
        with TemporaryDirectory() as directory:
            db = Path(directory) / "test.duckdb"
            old = Visit(1, DEMO_DATE, "А")
            import_visits(db, [old])
            changed = [
                Visit(1, DEMO_DATE, "И"),
                Visit(1, DEMO_DATE, "А", [Service("Осмотр", Decimal(1000))]),
            ]
            for card in changed:
                with self.assertRaisesRegex(ValueError, "конфликт"):
                    import_visits(db, [Visit(2, DEMO_DATE, "Б"), card])
                self.assertEqual(read_visits(db), [old])

    def test_priority_is_single_and_flags_keep_support(self):
        q = {c.patient: c for c in contact_queue(group_visits(demo_visits()), DEMO_DATE, 62)}
        self.assertEqual(q["Е"].action.rule, REVIEW)
        self.assertEqual([s.rule for s in q["Е"].other], [IMPLANT, RETURN])
        self.assertEqual(q["Е"].action.service, "Временная коронка на имплантате")
        self.assertEqual(q["А"].action.rule, IMPLANT)
        self.assertEqual(q["Б"].action.rule, RETURN)
        self.assertNotIn("Г", q)
        self.assertNotIn("Д", q)

    def test_implant_removal_and_interval(self):
        history = [Visit(1, date(2025, 5, 1), "А", [Service("Установка имплантата", None)])]
        self.assertEqual(contact_queue(group_visits(history), DEMO_DATE, 730, 650), [])
        self.assertEqual(contact_queue(group_visits(history), DEMO_DATE, 730, 365)[0].action.rule, IMPLANT)
        history.append(Visit(2, date(2025, 6, 1), "А", [Service("Удаление имплантата", None)]))
        self.assertEqual(contact_queue(group_visits(history), DEMO_DATE, 730, 365), [])

    def test_followup_uses_mature_cohort_and_skips_blank_visits(self):
        old = DEMO_DATE - timedelta(days=200)
        item = Service("Осмотр", Decimal(1000))
        visits = [Visit(1, old, "А", [item]), Visit(2, old, "А", [item]),
                  Visit(3, old + timedelta(days=15), "А"),
                  Visit(4, old + timedelta(days=60), "А", [item]),
                  Visit(5, DEMO_DATE - timedelta(days=60), "Б", [item])]
        groups = group_visits(visits)
        self.assertEqual(calibration(groups, DEMO_DATE), (60, [60], 1))
        figures = analyze(visits, groups, DEMO_DATE, [])
        self.assertEqual(figures["followup_eligible"], 1)
        self.assertEqual(figures["followup_returned"], 1)
        self.assertEqual(figures["known_checks"], 1)
        self.assertEqual(figures["empty_cards"], 1)
        self.assertEqual(figures["total_revenue"], Decimal(4000))

    def test_pilot_split_is_balanced_and_reproducible(self):
        queue = [c for c in contact_queue(group_visits(demo_visits()), DEMO_DATE, 62) if c.action.rule != REVIEW]
        assignments = assign_pilot(queue)
        self.assertEqual(assignments, assign_pilot(list(reversed(queue))))
        self.assertEqual(len(assignments), 7)
        self.assertEqual(list(assignments.values()).count("Контакт"), 3)
        self.assertEqual(project_effect(100, 5000, .4, 50, .05), (5, 25_000, 5_000, 5_000))


if __name__ == "__main__":
    unittest.main()
