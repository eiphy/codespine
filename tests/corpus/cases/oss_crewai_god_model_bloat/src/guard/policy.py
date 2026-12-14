from core.profile import WorkflowProfile


def read_approval(profile: WorkflowProfile) -> str:
    return f"{profile.approval_mode}:{profile.approval_owner}"
