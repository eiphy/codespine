from flatapp._internal import SecretCredential


def read_cred(cred: SecretCredential) -> str:
    return cred.issuer
