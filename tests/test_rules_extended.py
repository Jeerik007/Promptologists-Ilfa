import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from ilfa.model import Visit, Service
from ilfa.rules import HYGIENE, ORTHO, REGULAR, HISTORY_REVIEW, contact_queue, group_visits
from ilfa.workflow import blocked_reason, load_state, save_draft, save_patient, patient_ref

NOW=date(2026,9,30)


def v(i,days,name,patient="A"):
    return Visit(i,NOW-timedelta(days=days),patient,[Service(name,Decimal(100))])


class ExtendedRuleTests(unittest.TestCase):
    def test_hygiene_and_ortho_are_specific_and_respect_recent_card(self):
        queue=contact_queue(group_visits([v(1,200,"Профессиональная гигиена полости рта")]),NOW,90)
        self.assertEqual(queue[0].action.rule,HYGIENE)
        queue=contact_queue(group_visits([v(1,70,"Ортодонтическая коррекция (плановое посещение)")]),NOW,90)
        self.assertEqual(queue[0].action.rule,ORTHO)
        self.assertEqual(contact_queue(group_visits([v(1,200,"Профессиональная гигиена полости рта"),
            Visit(2,NOW-timedelta(days=5),"A")]),NOW,90),[])
        queue=contact_queue(group_visits([v(1,200,"Ортодонтическая зубная щётка")]),NOW,90)
        self.assertNotEqual(queue[0].action.rule,ORTHO)

    def test_regular_needs_different_days(self):
        history=[v(1,250,"Осмотр"),v(2,240,"Осмотр"),v(3,200,"Осмотр")]
        self.assertEqual(contact_queue(group_visits(history),NOW,90)[0].action.rule,REGULAR)
        same=[v(i,200,"Осмотр") for i in (1,2,3)]
        self.assertEqual(contact_queue(group_visits(same),NOW,90),[])

    def test_history_review_is_internal_and_precedes_contact(self):
        history=[v(1,200,"Временная пломба"),v(2,70,"Профессиональная гигиена полости рта")]
        queue=contact_queue(group_visits(history),NOW,90,history_review=True)
        self.assertEqual(queue[0].action.rule,HISTORY_REVIEW)
        self.assertEqual(queue[0].action.visit.id,1)

    def test_future_cards_do_not_trigger_signals(self):
        history=[v(1,-10,"Временная пломба")]
        self.assertEqual(contact_queue(group_visits(history),NOW,90,history_review=True),[])

    def test_contact_exclusions_and_explicit_log_are_persistent(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/"workflow.json"
            save_patient("private","Отказ от контакта",path=path)
            state=load_state(path)
            self.assertNotIn("private",path.read_text(encoding="utf-8"))
            self.assertEqual(blocked_reason(state["patients"][patient_ref("private")],NOW),"Отказ от контакта")
            save_patient("private","Можно связаться",NOW-timedelta(days=5),path=path)
            self.assertTrue(blocked_reason(load_state(path)["patients"][patient_ref("private")],NOW))
            self.assertFalse(blocked_reason(load_state(path)["patients"][patient_ref("private")],NOW+timedelta(days=30)))
            save_draft("private","rule","Текст","Шаблон","","SMS","v1",path=path)
            self.assertEqual(len(load_state(path)["drafts"]),1)
            self.assertEqual(load_state(path)["patients"][patient_ref("private")]["contacted_on"],"2026-09-25")

    def test_corrupt_state_fails_closed(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/"workflow.json"
            path.write_text("broken",encoding="utf-8")
            with self.assertRaises(ValueError): load_state(path)


if __name__=="__main__": unittest.main()
