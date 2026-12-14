def build_auth_params(
    response_type: str,
    client_id: str,
    redirect_uri: str,
    scope: str,
    code_challenge: str,
    code_challenge_method: str,
    oauth_state: str,
    resource: str,
) -> dict[str, str]:
    auth_params = {
        "response_type": response_type,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "oauth_state": oauth_state,
        "resource": resource,
    }
    return auth_params


def encode_auth_params(auth_params: dict[str, str]) -> str:
    return (
        f"{auth_params['response_type']}&{auth_params['client_id']}"
        f"&{auth_params['redirect_uri']}&{auth_params['scope']}"
        f"&{auth_params['code_challenge']}&{auth_params['code_challenge_method']}"
        f"&{auth_params['oauth_state']}&{auth_params['resource']}"
    )
