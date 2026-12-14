from wrap_b.consume import forward_handle, read_handle


def wrap_handle(raw: str) -> str:
    box = {"handle": raw}
    return read_handle(forward_handle(box))
