from pydantic import BaseModel


class GrantRequest(BaseModel):
    response_type: str
    client_id: str
    redirect_uri: str
    scope: str
    code_challenge: str
    code_challenge_method: str
    oauth_state: str
    resource: str
