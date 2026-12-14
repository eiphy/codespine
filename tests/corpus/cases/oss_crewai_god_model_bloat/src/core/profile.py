from pydantic import BaseModel


class WorkflowProfile(BaseModel):
    persona_role: str
    persona_goal: str
    model_name: str
    temperature: float
    memory_backend: str
    memory_window: int
    retry_budget: int
    timeout_seconds: float
    audit_channel: str
    audit_sample_rate: float
    cache_namespace: str
    cache_ttl_sec: int
    approval_mode: str
    approval_owner: str
    trace_tag: str
    trace_enabled: bool
