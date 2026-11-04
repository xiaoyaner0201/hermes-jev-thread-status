"""Trusted local publisher API. No HTTP listener, model tools, or public auth booleans.

Caller owns an enrolled publisher handle, supplies the real SDK delivery message ID,
and can optionally install an independent task ledger. Always GET the exact message.
External transport consumers (schedulers, workflow tools) are NOT wired by this library.
"""
import asyncio
import time
from .closure import Receipt
from .engine import Event


class Publisher:
    def __init__(self, consumer, peer, name, author):
        self.consumer, self.peer, self.name, self.author = consumer, peer, name, author

    async def delivered(self, *, thread, task, message, generation, body, phase,
                        session_id='', turn_id=''):
        scope = self.consumer.scopes.get(thread)
        if (scope is None or scope.task != task or phase not in ('stage', 'final')
                or self.consumer.generations.get(thread) != generation
                or thread in self.consumer.stopped or not isinstance(body, str)
                or not body or len(body) > 8000 or not isinstance(message, str) or not message.isdigit()
                or type(session_id) is not str or type(turn_id) is not str or bool(session_id) != bool(turn_id)):
            return False
        try:
            async with asyncio.timeout(10):
                observed = await self.peer.get_message(thread, message)
            if (observed.get('id') != message or observed.get('author_id') != self.author
                    or observed.get('bot') is not True or observed.get('content') != body):
                self.consumer.diagnostics['publisher_receipt_mismatch'] += 1
                return False
            timestamp = observed.get('delivered_at')
            if type(timestamp) not in (int, float) or not 0 < timestamp <= time.time():
                return False
        except Exception:
            self.consumer.diagnostics['publisher_receipt_failed'] += 1
            return False
        receipt = Receipt(thread, task, self.name, message, timestamp, generation, phase)
        return self.consumer.submit_verified(Event(thread, 'assistant_message', f'{self.name}:{message}:{phase}',
                                          generation, body, phase=phase, receipt=receipt,
                                          session_id=session_id, turn_id=turn_id))
