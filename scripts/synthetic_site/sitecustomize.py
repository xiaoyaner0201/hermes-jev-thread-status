"""Test-only synthetic Discord redirection and loopback-only network tripwire.

No Hermes core monkeypatches. Never use this PYTHONPATH in a real runtime.
"""
import os
import socket
import sys
from pathlib import Path

# Never let host imports hydrate a developer/production .env. Test-owned homes
# and scratch may contain deliberately synthetic dotenv fixtures.
def credential_guard(event, args):
    if event != 'open' or not isinstance(args[0], (str, bytes, os.PathLike)):
        return
    path = Path(os.fsdecode(args[0])).resolve()
    if path.name == '.env' or path.name.startswith('.env.'):
        roots = (Path(os.environ['HOME']).resolve(), Path(os.environ['TMPDIR']).resolve())
        if not any(path.is_relative_to(root) for root in roots):
            raise PermissionError('SYNTHETIC TEST forbids non-test dotenv access')

sys.addaudithook(credential_guard)

api = os.getenv('HERMES_STANDIN_DISCORD_API')
gateway = os.getenv('HERMES_STANDIN_DISCORD_GATEWAY')
if api:
    import discord.http
    import discord.gateway
    import yarl
    discord.http.Route.BASE = api
    discord.gateway.DiscordWebSocket.DEFAULT_GATEWAY = yarl.URL(gateway)
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_getaddrinfo = socket.getaddrinfo
    def connect(self, address):
        if isinstance(address, tuple) and address[0] not in ('127.0.0.1', '::1', 'localhost'):
            raise OSError('SYNTHETIC TEST forbids external network')
        return original_connect(self, address)
    def connect_ex(self, address):
        if isinstance(address, tuple) and address[0] not in ('127.0.0.1', '::1', 'localhost'):
            raise OSError('SYNTHETIC TEST forbids external network')
        return original_connect_ex(self, address)
    def getaddrinfo(host, *args, **kwargs):
        if host not in ('127.0.0.1', '::1', 'localhost', None):
            raise OSError('SYNTHETIC TEST forbids external DNS')
        return original_getaddrinfo(host, *args, **kwargs)
    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    socket.getaddrinfo = getaddrinfo
