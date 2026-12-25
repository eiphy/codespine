def emit_receipt(payload: dict[str, object]) -> str:
    return (
        f"{payload['receipt_id']}:{payload['merchant_ref']}:"
        f"{payload['total_cents']}:{payload['tax_code']}"
    )
