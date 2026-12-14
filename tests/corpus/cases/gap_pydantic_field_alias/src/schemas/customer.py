from pydantic import BaseModel, Field


class CustomerPayload(BaseModel):
    first_name: str = Field(alias="firstName")
    last_name: str = Field(alias="lastName")
    email_addr: str = Field(alias="emailAddress")
    account_tier: str = Field(serialization_alias="accountTier")
