def build_customer_wire(
    first_name: str,
    last_name: str,
    email_addr: str,
    account_tier: str,
) -> dict[str, str]:
    body = {
        "firstName": first_name,
        "lastName": last_name,
        "emailAddress": email_addr,
        "accountTier": account_tier,
    }
    return body


def read_customer_wire(body: dict[str, str]) -> str:
    return f"{body['firstName']} {body['lastName']} <{body['emailAddress']}> [{body['accountTier']}]"
