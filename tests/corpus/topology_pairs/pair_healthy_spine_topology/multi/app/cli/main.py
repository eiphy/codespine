from app.api.routes import handle_event, make_event
from app.notify.mailer import notify_event
from app.storage.repo import load_event, save_event
from app.worker.jobs import dispatch_event


def main() -> str:
    ev = make_event("e1")
    return f"{handle_event(ev)}:{save_event(load_event('e2'))}:{dispatch_event(ev)}:{notify_event(ev)}"


if __name__ == "__main__":
    _ = main()
