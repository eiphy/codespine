from flatapp.context import FlatGodContext


def use_a(ctx: FlatGodContext) -> str:
    return ctx.f01 + ctx.f02
