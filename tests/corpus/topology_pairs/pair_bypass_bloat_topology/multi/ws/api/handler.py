from ws.auth._internal import SecretToken


def read_token(tok: SecretToken) -> str:
    return tok.issuer
