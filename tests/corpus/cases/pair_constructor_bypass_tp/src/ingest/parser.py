from orders.models import OrderRecord


def ingest_unsafe(raw: dict[str, object]) -> OrderRecord:
    return OrderRecord(**raw)
