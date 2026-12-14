from app.local_a.slip import LocalSlip


def unsafe_slip(raw: dict[str, object]) -> LocalSlip:
    return LocalSlip(**raw)
