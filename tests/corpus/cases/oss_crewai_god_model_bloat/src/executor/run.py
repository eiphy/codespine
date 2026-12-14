from core.profile import WorkflowProfile


def read_model_opts(profile: WorkflowProfile) -> str:
    return f"{profile.model_name}:{profile.temperature}"


def read_limits(profile: WorkflowProfile) -> float:
    return profile.retry_budget + profile.timeout_seconds
