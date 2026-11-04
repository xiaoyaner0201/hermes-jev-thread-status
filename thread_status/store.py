"""Bounded durable state; no conversation bodies or credentials are persisted."""
import json
from pathlib import Path
import sqlite3
import fcntl
from hashlib import sha256
from types import MappingProxyType

THREAD_PREFIX_LIMIT = 16
OWNED_THREAD_LIMIT = 1024


class Store:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lease = path.with_suffix('.writer.lock').open('a')
        try:
            fcntl.flock(self.lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lease.close()
            raise ValueError('state_writer_conflict') from None
        self.db = None
        try:
            self.db = sqlite3.connect(path)
            self._initialize()
        except Exception:
            self.close()
            raise

    def _initialize(self):
        version = self.db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, 1):
            raise ValueError('unsupported_state_version')
        # DDL and the one-time legacy snapshot must commit together.
        self.db.execute('BEGIN')
        self.db.execute('PRAGMA user_version=1')
        self.db.execute('CREATE TABLE IF NOT EXISTS owned (prefix TEXT PRIMARY KEY)')
        # Snapshot pre-thread-tracking evidence exactly once. New global rows
        # remain recognition-only outside their own thread, even after restart.
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='legacy_owned'").fetchone():
            self.db.execute('CREATE TABLE legacy_owned (prefix TEXT PRIMARY KEY)')
            self.db.execute('INSERT INTO legacy_owned SELECT prefix FROM owned')
        self.db.execute('CREATE TABLE IF NOT EXISTS thread_owned '
                        '(thread TEXT NOT NULL, prefix TEXT NOT NULL, PRIMARY KEY (thread,prefix))')
        self.db.execute('CREATE TABLE IF NOT EXISTS candidates (thread TEXT PRIMARY KEY, data TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS outcomes (thread TEXT PRIMARY KEY, code TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS business_projection (thread TEXT PRIMARY KEY, fingerprint TEXT NOT NULL)')
        self.db.commit()
        self.legacy_owned = tuple(row[0] for row in self.db.execute('SELECT prefix FROM legacy_owned ORDER BY prefix'))
        self._load_thread_owned()

    def _load_thread_owned(self):
        rows = {}
        for thread, prefix in self.db.execute('SELECT thread,prefix FROM thread_owned ORDER BY rowid'):
            rows.setdefault(thread, []).append(prefix)
        # Replace, never mutate: hook threads may hold an older immutable snapshot.
        self.thread_owned = MappingProxyType({t: tuple(prefixes) for t, prefixes in rows.items()})

    def owned(self):
        return tuple(row[0] for row in self.db.execute('SELECT prefix FROM owned ORDER BY prefix'))

    def own(self, display, *, thread=None):
        # Historical prefixes are only recorded after an actual successful plugin rename.
        if len(self.owned()) >= 1024 and display not in self.owned():
            raise ValueError('ownership_limit')
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO owned VALUES (?)', (display,))
            if thread is not None:
                self.db.execute('INSERT OR IGNORE INTO thread_owned VALUES (?,?)', (thread, display))
                # FIFO by first verified insertion, not read/use/duplicate writes.
                # Thread age is its oldest surviving evidence row. SQL rowids
                # totally order insertions, so no wall-clock ties or randomness.
                self.db.execute('DELETE FROM thread_owned WHERE thread=? AND rowid NOT IN '
                                '(SELECT rowid FROM thread_owned WHERE thread=? ORDER BY rowid DESC LIMIT ?)',
                                (thread, thread, THREAD_PREFIX_LIMIT))
                self.db.execute('DELETE FROM thread_owned WHERE thread NOT IN '
                                '(SELECT thread FROM thread_owned GROUP BY thread '
                                'ORDER BY MIN(rowid) DESC LIMIT ?)', (OWNED_THREAD_LIMIT,))
        if thread is not None:
            self._load_thread_owned()

    def put(self, thread, data):
        if len(self.candidates()) >= 256 and thread not in self.candidates():
            raise ValueError('candidate_limit')
        self.db.execute('INSERT OR REPLACE INTO candidates VALUES (?,?)', (thread, json.dumps(data, allow_nan=False)))
        self.db.commit()

    def candidates(self):
        return {row[0]: json.loads(row[1]) for row in self.db.execute('SELECT thread,data FROM candidates')}

    def business_matches(self, thread, base):
        row = self.db.execute('SELECT fingerprint FROM business_projection WHERE thread=?', (thread,)).fetchone()
        return None if row is None else row[0] == sha256(base.encode()).hexdigest()

    def project_business(self, thread, base, *, overwrite=False):
        # Call only with a matching trusted native snapshot or a verified
        # authorized business write. Prefix ownership is separate. Persist no body.
        if self.business_matches(thread, base) is None:
            if self.db.execute('SELECT COUNT(*) FROM business_projection').fetchone()[0] >= 256:
                raise ValueError('business_projection_limit')
        elif not overwrite:
            return
        self.db.execute('INSERT OR REPLACE INTO business_projection VALUES (?,?)',
                        (thread, sha256(base.encode()).hexdigest()))
        self.db.commit()

    def outcome(self, thread, code):
        self.db.execute('DELETE FROM candidates WHERE thread=?', (thread,))
        self.db.execute('INSERT OR REPLACE INTO outcomes VALUES (?,?)', (thread, code))
        self.db.execute('DELETE FROM outcomes WHERE rowid NOT IN (SELECT rowid FROM outcomes ORDER BY rowid DESC LIMIT 256)')
        self.db.commit()

    def record_result(self, thread, code):
        self.db.execute('INSERT OR REPLACE INTO outcomes VALUES (?,?)', (thread, code))
        self.db.execute('DELETE FROM outcomes WHERE rowid NOT IN (SELECT rowid FROM outcomes ORDER BY rowid DESC LIMIT 256)')
        self.db.commit()

    def results(self):
        return dict(self.db.execute('SELECT thread,code FROM outcomes'))

    def forget_idle(self, thread):
        if thread in self.candidates():
            raise ValueError('cannot_forget_closure_work')
        self.db.execute('DELETE FROM business_projection WHERE thread=?', (thread,))
        self.db.execute('DELETE FROM outcomes WHERE thread=?', (thread,))
        self.db.commit()

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None
        if not self.lease.closed:
            fcntl.flock(self.lease, fcntl.LOCK_UN)
            self.lease.close()
