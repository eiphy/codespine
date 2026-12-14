from core.profile import WorkflowProfile


def read_audit(profile: WorkflowProfile) -> str:
    return f"{profile.audit_channel}:{profile.audit_sample_rate}"
