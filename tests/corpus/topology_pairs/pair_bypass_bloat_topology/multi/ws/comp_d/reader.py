from ws.core.context import WorkspaceContext


def use_d(ctx: WorkspaceContext) -> str:
    return ctx.f13 + ctx.f14
