"""Hermes directory-plugin entry point (relative imports preserve profile isolation)."""
def register(ctx):
    from .thread_status import register as implementation
    return implementation(ctx)
