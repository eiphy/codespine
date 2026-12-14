from auth import LedgerToken


def read_issuer(token: LedgerToken) -> str:
    return token.issuer
