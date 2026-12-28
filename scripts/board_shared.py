"""Elect one shared subscriber and exchange atomic snapshots per Rex endpoint."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat


class Shared:
    def __init__(self, root: Path, endpoint: str):
        self.root = Path(root)
        key = hashlib.sha256(endpoint.encode("utf-8")).hexdigest()[:32]
        self.lock_path = self.root / f"shared-{key}.lock"
        self.data_path = self.root / f"shared-{key}.json"
        self._lock = self._stamp = self._snapshot = None

    def _check(self):
        info = self.root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Use a private shared state directory")

    def try_lead(self) -> bool:
        if self._lock is not None:
            return True
        if not self.root.exists():
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._check()
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        lock = os.fdopen(fd, "r+")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return False
        except BaseException:
            lock.close()
            raise
        self._lock = lock
        return True

    def publish(self, payload: dict):
        if self._lock is None:
            raise ValueError("Not the shared leader")
        if not isinstance(payload, dict):
            raise ValueError("Expected a JSON object")
        tmp = self.data_path.with_name(self.data_path.name + ".new")
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
        tmp.replace(self.data_path)

    def read(self):
        try:
            self._check()
            fd = os.open(self.data_path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            self._stamp = self._snapshot = None
            return None
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            stamp = (info.st_dev, info.st_ino, info.st_mtime_ns)
            if stamp == self._stamp:
                return self._snapshot
            try:
                snapshot = json.loads(stream.read().decode("utf-8"))
            except ValueError:
                snapshot = None
        self._stamp, self._snapshot = stamp, snapshot if isinstance(snapshot, dict) else None
        return self._snapshot

    def close(self):
        lock, self._lock = self._lock, None
        if lock is not None:
            try:
                fcntl.flock(lock, fcntl.LOCK_UN)
            finally:
                lock.close()
