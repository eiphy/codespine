from svc_a.sink import relay_token, sink_alpha, sink_write_only


def emit_alpha() -> str:
    env = {"schema": "v1", "items": [], "ok": True, "result": "a"}
    return sink_alpha(env)


def wrap_token(tok: str) -> str:
    box = {"tok": tok}
    return relay_token(box)


def emit_write_only() -> None:
    stats = {"hits": 1, "misses": 2, "ratio": 3}
    sink_write_only(stats)
