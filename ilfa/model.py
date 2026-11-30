from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class Service:
    name: str | None
    amount: Decimal | None
    quantity: Decimal | None = None


@dataclass
class Visit:
    id: int
    day: date
    patient: str
    services: list[Service] = field(default_factory=list)
    patient_id: str | None = None

    @property
    def group_key(self) -> str:
        return f"id:{self.patient_id}" if self.patient_id else self.patient

    @property
    def documented_services(self) -> list[str]:
        return [line.name for line in self.services if line.name]

    @property
    def revenue(self) -> Decimal | None:
        amounts = [line.amount for line in self.services if line.amount is not None]
        return sum(amounts, Decimal(0)) if amounts else None


def visits_compatible(old: Visit, new: Visit) -> bool:
    """Unknown identifiers and quantities can be enriched."""
    return ((old.id, old.day) == (new.id, new.day)
            and (old.patient_id == new.patient_id if old.patient_id and new.patient_id
                 else old.patient == new.patient)
            and len(old.services) == len(new.services)
            and all(a.name == b.name and a.amount == b.amount
                    and (a.quantity is None or b.quantity is None or a.quantity == b.quantity)
                    for a, b in zip(old.services, new.services)))
