import unittest
from decimal import Decimal
from ilfa.importer import service_line
from datetime import date
from ilfa.model import Visit, Service, visits_compatible


class QuantityTests(unittest.TestCase):
    def test_quantity_precision_and_amount_precision_are_separate(self):
        line=service_line("Услуга","100,125","0,125")
        self.assertEqual(line.amount,Decimal("100.12"))
        self.assertEqual(line.quantity,Decimal("0.1250"))
        self.assertIsNone(service_line("Услуга",100).quantity)

    def test_invalid_quantity_does_not_silently_price_a_service(self):
        for value in (0,-1,"NaN","Infinity","bad"):
            with self.assertRaises(ValueError): service_line("Услуга",100,value)

    def test_legacy_quantity_can_be_enriched_but_known_conflict_is_rejected(self):
        old=Visit(1,date(2026,1,1),"A",[Service("Услуга",Decimal(100))])
        known=Visit(1,date(2026,1,1),"A",[Service("Услуга",Decimal(100),Decimal(2))])
        conflict=Visit(1,date(2026,1,1),"A",[Service("Услуга",Decimal(100),Decimal(3))])
        self.assertTrue(visits_compatible(old,known))
        self.assertTrue(visits_compatible(known,old))
        self.assertFalse(visits_compatible(known,conflict))


if __name__=="__main__": unittest.main()
