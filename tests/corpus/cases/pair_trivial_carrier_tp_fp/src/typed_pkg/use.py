from typed_pkg.models import RichPayload


def describe_payload(item: RichPayload) -> str:
    return f"{item.trace_ref}:{item.region}:{item.payload_size}"
