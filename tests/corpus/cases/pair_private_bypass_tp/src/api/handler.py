from auth._internal import LedgerToken


def read_issuer(token: LedgerToken) -> str:
    return token.issuer
