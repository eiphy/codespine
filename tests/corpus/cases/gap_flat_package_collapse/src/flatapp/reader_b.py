from flatapp.context import FlatGodContext


def use_b(ctx: FlatGodContext) -> str:
    return ctx.f05 + ctx.f06


def use_b2(ctx: FlatGodContext) -> str:
    return ctx.f05
