def format_invoice(payload: dict[str, object]) -> str:
    return (
        f"{payload['invoice_id']}:{payload['customer_ref']}:"
        f"{payload['amount_cents']}:{payload['currency_code']}"
    )
