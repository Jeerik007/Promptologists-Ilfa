from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class Service:
    name: str | None
    amount: Decimal | None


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
