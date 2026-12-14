from flatpkg.jobs import dispatch_event
from flatpkg.mailer import notify_event
from flatpkg.repo import load_event, save_event
from flatpkg.routes import handle_event, make_event


def main() -> str:
    ev = make_event("e1")
    return f"{handle_event(ev)}:{save_event(load_event('e2'))}:{dispatch_event(ev)}:{notify_event(ev)}"


if __name__ == "__main__":
    _ = main()
