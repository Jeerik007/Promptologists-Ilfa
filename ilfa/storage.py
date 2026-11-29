import os
from collections.abc import Iterable
from contextlib import contextmanager
from pathlib import Path

import duckdb

from ilfa.model import Service, Visit, visits_compatible


DB_PATH = Path(os.environ.get("ILFA_DB", Path(__file__).resolve().parents[1] / "data" / "ilfa.duckdb"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS visits (
    id BIGINT PRIMARY KEY,
    day DATE NOT NULL,
    patient VARCHAR NOT NULL
);
CREATE TABLE IF NOT EXISTS services (
    visit_id BIGINT REFERENCES visits(id),
    line_no INTEGER NOT NULL,
    name VARCHAR,
    amount DECIMAL(16, 2),
    quantity DECIMAL(16, 4),
    PRIMARY KEY (visit_id, line_no)
);
"""


@contextmanager
def connection(path: Path, *, read_only: bool):
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(path), read_only=read_only) as db:
        yield db


def import_visits(path: Path, visits: Iterable[Visit]) -> tuple[int, int]:
    visits = list(visits)
    with connection(path, read_only=False) as db:
        db.execute(SCHEMA)
        columns = {row[1] for row in db.execute("PRAGMA table_info('services')").fetchall()}
        if "quantity" not in columns:
            db.execute("ALTER TABLE services ADD COLUMN quantity DECIMAL(16, 4)")
        db.execute("BEGIN")
        try:
            known = {visit.id: visit for visit in _stored_visits(db)}
            added = []
            skipped = 0
            for visit in visits:
                if visit.id not in known:
                    known[visit.id] = visit
                    added.append(visit)
                elif visits_compatible(known[visit.id], visit):
                    skipped += 1
                    for num, (old, new) in enumerate(zip(known[visit.id].services, visit.services), start=1):
                        if old.quantity is None and new.quantity is not None:
                            db.execute("UPDATE services SET quantity=? WHERE visit_id=? AND line_no=?",
                                       [new.quantity, visit.id, num])
                    # Later duplicate rows in the same batch must see enriched quantities.
                    known[visit.id] = Visit(visit.id, visit.day, visit.patient, [
                        Service(a.name, a.amount, b.quantity if b.quantity is not None else a.quantity)
                        for a, b in zip(known[visit.id].services, visit.services)
                    ])
                else:
                    raise ValueError(f"Визит № {visit.id} имеет конфликт с сохранённой карточкой")
            if added:
                added = [known[v.id] for v in added]
                db.executemany("INSERT INTO visits VALUES (?, ?, ?)", [
                    (v.id, v.day, v.patient) for v in added
                ])
                lines = [
                    (v.id, num, item.name, item.amount, item.quantity)
                    for v in added for num, item in enumerate(v.services, start=1)
                ]
                if lines:
                    db.executemany("INSERT INTO services (visit_id,line_no,name,amount,quantity) VALUES (?, ?, ?, ?, ?)", lines)
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
    return len(added), skipped


def read_visits(path: Path) -> list[Visit]:
    with connection(path, read_only=True) as db:
        return _stored_visits(db)


def _stored_visits(db) -> list[Visit]:
    columns = {row[1] for row in db.execute("PRAGMA table_info('services')").fetchall()}
    quantity = "s.quantity" if "quantity" in columns else "NULL"
    rows = db.execute(f"""
        SELECT v.id, v.day, v.patient, s.line_no, s.name, s.amount, {quantity}
        FROM visits v LEFT JOIN services s ON v.id = s.visit_id
        ORDER BY v.day, v.id, s.line_no
    """).fetchall()
    visits = {}
    for visit_id, day, patient, line_no, name, amount, quantity in rows:
        if visit_id not in visits:
            visits[visit_id] = Visit(visit_id, day, patient)
        if line_no is not None:
            visits[visit_id].services.append(Service(name, amount, quantity))
    return list(visits.values())
