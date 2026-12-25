from svc_b.sink import sink_beta


def emit_beta() -> str:
    env = {"schema": "v1", "items": [], "ok": True, "result": "b"}
    return sink_beta(env)
