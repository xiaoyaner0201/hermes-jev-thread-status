"""Gateway-test-only injection; never imported by the production plugin."""
import asyncio
from pathlib import Path


def install(consumer, path):
    target = Path(path)

    def clock():
        return float(target.read_text())

    async def sleep(delay):
        due = clock() + delay
        while clock() < due:
            await asyncio.sleep(.01)

    original = consumer.__init__

    def init(self, *args, **kwargs):
        kwargs.update(clock=clock, sleep=sleep)
        original(self, *args, **kwargs)

    consumer.__init__ = init
