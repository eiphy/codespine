from app.models import ActiveRecord


def main() -> str:
    rec = ActiveRecord(record_ref="r1", title="ok")
    return rec.title


if __name__ == "__main__":
    _ = main()
