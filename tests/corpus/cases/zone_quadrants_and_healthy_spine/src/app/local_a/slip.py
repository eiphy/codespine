from dataclasses import dataclass


@dataclass(frozen=True)
class LocalSlip:
    slip_id: str
    slip_note: str
    slip_code: int

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> "LocalSlip":
        return cls(
            slip_id=str(raw["slip_id"]),
            slip_note=str(raw["slip_note"]),
            slip_code=int(raw["slip_code"]),
        )
