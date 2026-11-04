"""Local-only validate/status/doctor. Never contacts Discord or any provider."""
import argparse
import json
from pathlib import Path
import sqlite3
import yaml
from .config import load
from .operations import parse_operations


def setup_parser(parser):
    parser.add_argument('action', choices=('validate', 'status', 'doctor'))
    parser.add_argument('--config', type=Path)
    parser.add_argument('--operations', type=Path)
    parser.add_argument('--state-dir', type=Path)


def run_cli(args):
    from .integration import GAPS
    result = {'action': args.action}
    if args.config:
        cfg = load(args.config)
        result.update(valid=True, config_revision=cfg.revision, prefixes=len(cfg.prefixes), triggers=dict(cfg.enabled), auto_title=cfg.auto_title)
    elif args.action == 'validate':
        raise ValueError('validate requires --config')
    if args.operations:
        from .config import UniqueLoader
        import yaml
        ops = parse_operations(yaml.load(args.operations.read_text(), Loader=UniqueLoader) or {})
        result['operations'] = {'enabled': ops.enabled, 'enrolled_threads': len(ops.scopes),
                                'dynamic_threads': 0, 'enroll_parent_count': len(ops.enroll_parents),
                                'exclude_thread_count': len(ops.exclude_threads),
                                'archive_enabled': ops.archive_enabled, 'exclusive_archive_writer': ops.exclusive_archive_writer}
    if args.state_dir:
        status = args.state_dir / 'status.json'
        result['last_runtime_snapshot'] = json.loads(status.read_text()) if status.is_file() else None
        dbfile = args.state_dir / 'state.db'
        if dbfile.is_file():
            with sqlite3.connect(dbfile.resolve().as_uri() + '?mode=ro', uri=True) as db:
                result['outcomes'] = dict(db.execute('SELECT thread,code FROM outcomes'))
                result['candidates'] = {t: json.loads(d) for t, d in db.execute('SELECT thread,data FROM candidates')}
    if args.action == 'doctor':
        result.update(host_basis='bf4cf32dc47f72e937ad8f925a365520c8ef5e74', capability_gaps=GAPS,
                      network_attempted=False, production_state='not_probed',
                      note='Offline diagnostics only; no credential discovery, permission probe, provider call or writer handover.')
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def main():
    parser = argparse.ArgumentParser(prog='hermes-thread-status')
    setup_parser(parser)
    args = parser.parse_args()
    try:
        return run_cli(args)
    except (ValueError, OSError, sqlite3.Error, yaml.YAMLError):
        parser.exit(2, 'Configuration or local state invalid/unreadable; no external action taken.\n')
