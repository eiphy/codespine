from app.api.routes import copy_inv, handle_env, make_env, make_inv, restore_inv
from app.core.envelope import CoreEnvelope
from app.local_b.bypass import unsafe_slip
from app.notify.mailer import notify_env, notify_inv
from app.storage.repo import load_env, save_env, save_inv
from app.tiny_a.tags import MinorTag
from app.tiny_b.use import format_tag
from app.worker.jobs import dispatch_env, dispatch_inv


def main() -> str:
    env: CoreEnvelope = make_env("e1")
    inv = restore_inv(copy_inv(make_inv("i1")))
    slip = unsafe_slip({"slip_id": "s1", "slip_note": "ok", "slip_code": 1})
    tag = format_tag(MinorTag(tag_key="k", tag_value="v"))
    return (
        handle_env(env)
        + save_env(load_env("e2"))
        + dispatch_env(env)
        + notify_env(env)
        + save_inv(inv)
        + dispatch_inv(inv)
        + notify_inv(inv)
        + slip.slip_id
        + tag
    )


if __name__ == "__main__":
    _ = main()
