from ws.core.context import WorkspaceContext


def use_b(ctx: WorkspaceContext) -> str:
    return ctx.f05 + ctx.f06


def use_b2(ctx: WorkspaceContext) -> str:
    return ctx.f05
