from ext.emit import emit_receipt


def build_receipt_dict(
    receipt_id: str,
    merchant_ref: str,
    total_cents: int,
    tax_code: str,
) -> str:
    payload = {
        "receipt_id": receipt_id,
        "merchant_ref": merchant_ref,
        "total_cents": total_cents,
        "tax_code": tax_code,
    }
    return emit_receipt(payload)
