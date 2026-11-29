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

    @property
    def documented_services(self) -> list[str]:
        return [line.name for line in self.services if line.name]

    @property
    def revenue(self) -> Decimal | None:
        amounts = [line.amount for line in self.services if line.amount is not None]
        return sum(amounts, Decimal(0)) if amounts else None


def visits_compatible(old: Visit, new: Visit) -> bool:
    """Unknown quantity can be enriched; conflicting known values cannot."""
    return ((old.id, old.day, old.patient) == (new.id, new.day, new.patient)
            and len(old.services) == len(new.services)
            and all(a.name == b.name and a.amount == b.amount
                    and (a.quantity is None or b.quantity is None or a.quantity == b.quantity)
                    for a, b in zip(old.services, new.services)))
