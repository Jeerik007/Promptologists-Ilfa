"""Integration checks; require the DuckDB dependency from requirements.txt."""
import unittest
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

from importlib.util import find_spec
from ilfa.model import Service, Visit


@unittest.skipUnless(find_spec("duckdb"), "Нужен установленный duckdb для проверки миграции")
class StorageUpgradeTests(unittest.TestCase):
    def test_legacy_read_enrichment_idempotence_and_quantity_conflict(self):
        import duckdb
        from ilfa.storage import import_visits, read_visits
        with TemporaryDirectory() as folder:
            path=Path(folder)/"legacy.duckdb"
            with duckdb.connect(str(path)) as db:
                db.execute("CREATE TABLE visits(id BIGINT PRIMARY KEY, day DATE, patient VARCHAR)")
                db.execute("CREATE TABLE services(visit_id BIGINT, line_no INTEGER, name VARCHAR, amount DECIMAL(16,2), PRIMARY KEY(visit_id,line_no))")
                db.execute("INSERT INTO visits VALUES (1,'2026-01-01','A')")
                db.execute("INSERT INTO services VALUES (1,1,'Услуга',100)")
            self.assertIsNone(read_visits(path)[0].services[0].quantity)
            enriched=Visit(1,date(2026,1,1),"A",[Service("Услуга",D(100),D(2))])
            self.assertEqual(import_visits(path,[enriched]),(0,1))
            self.assertEqual(read_visits(path),[enriched])
            self.assertEqual(import_visits(path,[enriched]),(0,1))
            conflict=Visit(1,date(2026,1,1),"A",[Service("Услуга",D(100),D(3))])
            with self.assertRaises(ValueError):
                import_visits(path,[Visit(2,date(2026,1,2),"B"),conflict])
            self.assertEqual(read_visits(path),[enriched])

    def test_new_card_duplicates_enrich_before_insert(self):
        from ilfa.storage import import_visits, read_visits
        with TemporaryDirectory() as folder:
            path=Path(folder)/"new.duckdb"
            old=Visit(1,date(2026,1,1),"A",[Service("Услуга",D(100))])
            new=Visit(1,date(2026,1,1),"A",[Service("Услуга",D(100),D("0.125"))])
            self.assertEqual(import_visits(path,[old,new]),(1,1))
            self.assertEqual(read_visits(path),[new])


if __name__=="__main__": unittest.main()
