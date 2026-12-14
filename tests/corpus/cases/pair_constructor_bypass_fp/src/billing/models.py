from dataclasses import dataclass


@dataclass(frozen=True)
class InvoiceRecord:
    invoice_ref: str
    customer_code: str
    total_cents: int

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> "InvoiceRecord":
        return cls(
            invoice_ref=str(raw["invoice_ref"]),
            customer_code=str(raw["customer_code"]),
            total_cents=int(raw["total_cents"]),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "invoice_ref": self.invoice_ref,
            "customer_code": self.customer_code,
            "total_cents": self.total_cents,
        }
