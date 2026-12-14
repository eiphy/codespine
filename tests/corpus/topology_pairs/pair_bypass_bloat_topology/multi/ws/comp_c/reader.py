from ws.core.context import WorkspaceContext


def use_c(ctx: WorkspaceContext) -> str:
    return ctx.f09 + ctx.f10
