from ws.core.context import WorkspaceContext


def use_a(ctx: WorkspaceContext) -> str:
    return ctx.f01 + ctx.f02
