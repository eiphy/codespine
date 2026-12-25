from orders.model import DispatchJob, create_dispatch


def build_wire_note(
    dispatch_id: str,
    route_key: str,
    carrier_code: str,
    note_text: str,
) -> dict[str, str]:
    body = {
        "dispatch_id": dispatch_id,
        "route_key": route_key,
        "carrier_code": carrier_code,
        "note_text": note_text,
    }
    return body


def run_dispatch(dispatch_id: str, route_key: str) -> tuple[DispatchJob, DispatchJob]:
    first = create_dispatch(dispatch_id, route_key, "ground", 1, "us")
    second = create_dispatch(dispatch_id, route_key, "air", 2, "eu")
    return first, second
