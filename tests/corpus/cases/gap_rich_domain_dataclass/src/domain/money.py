from dataclasses import dataclass


@dataclass(frozen=True)
class MoneyAmount:
    amount_minor: int
    currency_code: str
    precision_scale: int

    def add(self, other: "MoneyAmount") -> "MoneyAmount":
        return MoneyAmount(self.amount_minor + other.amount_minor, self.currency_code, self.precision_scale)

    def subtract(self, other: "MoneyAmount") -> "MoneyAmount":
        return MoneyAmount(self.amount_minor - other.amount_minor, self.currency_code, self.precision_scale)

    def multiply(self, factor: int) -> "MoneyAmount":
        return MoneyAmount(self.amount_minor * factor, self.currency_code, self.precision_scale)

    def negate(self) -> "MoneyAmount":
        return MoneyAmount(-self.amount_minor, self.currency_code, self.precision_scale)
