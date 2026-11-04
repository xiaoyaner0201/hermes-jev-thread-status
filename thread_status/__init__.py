"""Standalone Hermes Discord thread-status plugin."""

def register(ctx):
    from .integration import register as implementation
    return implementation(ctx)
