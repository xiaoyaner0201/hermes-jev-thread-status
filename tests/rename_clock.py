"""Manually advanced monotonic clock/sleeper; no ten-minute test waits."""
import asyncio


async def settle():
    for _ in range(60):
        await asyncio.sleep(0)


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.waiters = []

    def __call__(self):
        return self.now

    async def sleep(self, delay):
        future = asyncio.get_running_loop().create_future()
        self.waiters.append((self.now + delay, future))
        try:
            await future
        finally:
            self.waiters = [(due, f) for due, f in self.waiters if f is not future]

    async def advance(self, seconds):
        self.now += seconds
        for due, future in tuple(self.waiters):
            if due <= self.now and not future.done():
                future.set_result(None)
        await settle()
