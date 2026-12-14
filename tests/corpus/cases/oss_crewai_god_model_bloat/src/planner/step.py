from core.profile import WorkflowProfile


def read_persona(profile: WorkflowProfile) -> str:
    return f"{profile.persona_role}:{profile.persona_goal}"
