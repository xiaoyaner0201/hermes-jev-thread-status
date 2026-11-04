"""Read-only compatibility with the pinned v0.22.2-line host; never import a runner.

Only the default launch home's exact live Discord adapter is supported. Source
fingerprints intentionally make host upgrades fail closed; cold SDK wiring remains
independent of this optional path. No host registry or wired set is changed.
"""
import asyncio
from hashlib import sha256
from pathlib import Path
import sys
import threading
import time

# Frozen source ABI, not a claim that these are public SDK interfaces.
HOST_SOURCES = {
    'gateway/run.py': '5ae263b65d6c02226d079bf7be822b953150aa6a4bdce91745cc67da3e687316',
    'gateway/authz_mixin.py': '3eb8d398b8b2848cd5b20cca448791fc375e5961c7c42450e795931cd3c6a5c1',
    'gateway/platforms/base.py': '96d2f0f680e796232b6d70353c475cf6a0a81b6ebf8ba36de18ad8cb91525fce',
    'hermes_constants.py': '8d55a41452b625061f1f2e2f507a7e7ffb2a396e711afcc7aee28b03a6e8fa9d',
}


class RecoveryUnavailable(ValueError):
    pass


class ReloadRecovery:
    recovery_timeout = 10.0
    writer_timeout = 3.0
    writer_interval = .05

    def _init_recovery(self):
        self.recovery_lock = threading.Lock()
        self.recovery_handle = None
        self.recovery_task = None
        self.recovery_loop = None
        self.recovery_abi = None
        self.recovery_notices = set()

    def _recovery_diagnostic(self, code):
        # Bounded reason vocabulary; never log exception strings, homes or tokens.
        if code not in self.recovery_notices:
            self.recovery_notices.add(code)
            self.diagnostics['reload_recovery_' + code] += 1
            from .integration import logger
            logger.info('discord-thread-status reload recovery: %s', code)

    def _resolve_recovery(self):
        constants = sys.modules.get('hermes_constants')
        authz = sys.modules.get('gateway.authz_mixin')
        config = sys.modules.get('gateway.config')
        if constants is None or authz is None or config is None:
            raise RecoveryUnavailable('host_unavailable')
        root = Path(constants.__file__).resolve().parent
        if self.recovery_abi is None:
            self.recovery_abi = all(sha256((root / path).read_bytes()).hexdigest() == digest
                                    for path, digest in HOST_SOURCES.items())
        if not self.recovery_abi:
            raise RecoveryUnavailable('host_incompatible')
        modules = []
        for name in ('gateway.run', '__main__'):
            module = sys.modules.get(name)
            if module is None or not getattr(module, '__file__', None):
                continue
            if Path(module.__file__).resolve() == root / 'gateway/run.py':
                modules.append(module)
        runners = {}
        for module in modules:
            ref = getattr(module, '_gateway_runner_ref', None)
            if not callable(ref):
                raise RecoveryUnavailable('runner_seam_missing')
            runner = ref()
            if runner is not None:
                runners[id(runner)] = (runner, module)
        if len(runners) != 1:
            raise RecoveryUnavailable('runner_missing' if not runners else 'runner_ambiguous')
        runner, module = next(iter(runners.values()))
        mixin = authz.GatewayAuthorizationMixin
        if (not isinstance(runner, module.GatewayRunner)
                or getattr(runner._authorization_adapter, '__func__', None) is not mixin._authorization_adapter
                or getattr(runner._adapters_for_profile, '__func__', None) is not mixin._adapters_for_profile):
            raise RecoveryUnavailable('runner_incompatible')
        owner = self.home.resolve()
        launch = getattr(module, '_hermes_home', None)
        if (not isinstance(launch, Path) or owner != launch.resolve()
                or owner != constants.get_routing_process_hermes_home().resolve()):
            raise RecoveryUnavailable('owner_home_mismatch')
        if getattr(runner, '_primary_profile_name', None) != 'default':
            raise RecoveryUnavailable('owner_profile_unsupported')
        platform = config.Platform.DISCORD
        adapter = runner._authorization_adapter(platform, 'default')
        if adapter is None:
            raise RecoveryUnavailable('adapter_missing')
        if (getattr(runner, 'adapters', {}).get(platform) is not adapter
                or getattr(adapter, 'gateway_runner', None) is not runner
                or getattr(adapter, '_owner_profile', None) not in (None, 'default')
                or getattr(adapter, 'platform', None) != platform):
            raise RecoveryUnavailable('adapter_owner_mismatch')
        native = getattr(adapter, '_client', None)
        discord = sys.modules.get('discord')
        if discord is None or not isinstance(native, discord.Client):
            raise RecoveryUnavailable('native_missing')
        if not native.is_ready() or native.is_closed():
            raise RecoveryUnavailable('native_disconnected')
        loop = native.loop
        if (not isinstance(loop, asyncio.AbstractEventLoop) or loop.is_closed() or not loop.is_running()
                or getattr(runner, '_gateway_loop', None) is not loop):
            raise RecoveryUnavailable('loop_unavailable')
        return native, adapter, loop

    def request_recovery(self):
        """Register/admission may run off-loop or under another turn's ContextVar."""
        if self.closed or not self.operations.enabled or self.native is not None:
            return
        with self.recovery_lock:
            if self.recovery_handle is not None or self.recovery_task is not None:
                return
            try:
                native, adapter, loop = self._resolve_recovery()
                deadline = time.monotonic() + self.recovery_timeout
                self.recovery_loop = loop
                self.recovery_handle = loop.call_soon_threadsafe(self._launch_recovery, native, adapter, deadline)
                self._recovery_diagnostic('queued')
            except RecoveryUnavailable as exc:
                self._recovery_diagnostic(str(exc))
            except Exception:
                self._recovery_diagnostic('host_unavailable')

    def _launch_recovery(self, native, adapter, deadline):
        with self.recovery_lock:
            self.recovery_handle = None
            if self.closed or not self.operations.enabled or self.native is not None:
                return
            if time.monotonic() >= deadline:
                self._recovery_diagnostic('queue_timeout')
                return
            self.recovery_task = asyncio.get_running_loop().create_task(
                self._recover(native, adapter), name='discord-thread-status-recovery')

    async def _recover(self, native, adapter):
        try:
            current, current_adapter, loop = self._resolve_recovery()
            if (self.closed or not self.operations.enabled or current is not native
                    or current_adapter is not adapter or loop is not asyncio.get_running_loop()):
                self._recovery_diagnostic('target_changed')
                return
            self.factory(native, adapter)
            if self.boot_task:
                async with asyncio.timeout(self.recovery_timeout):
                    await self.boot_task
            if self.consumer and not self.closed:
                self._recovery_diagnostic('started')
                self._save_report()
        except RecoveryUnavailable as exc:
            self._recovery_diagnostic(str(exc))
        except TimeoutError:
            self._recovery_diagnostic('startup_timeout')
        except asyncio.CancelledError:
            self._recovery_diagnostic('cancelled')
            raise
        except Exception:
            self._recovery_diagnostic('failed')

    def _cancel_recovery(self):
        with self.recovery_lock:
            if self.recovery_handle is not None:
                self.recovery_handle.cancel()
                self.recovery_handle = None
            if self.recovery_task and not self.recovery_task.done():
                self.recovery_task.cancel()
