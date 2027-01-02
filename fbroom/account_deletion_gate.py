"""Cross-process account write fencing for the single-volume cloud deployment."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import time
import uuid
from pathlib import Path


class AccountDeletionGateError(OSError):
    pass


def _account_key(user_id: str) -> str:
    if not isinstance(user_id, str) or not user_id or len(user_id) > 128:
        raise AccountDeletionGateError("Invalid account ID for deletion coordination")
    return hashlib.sha256(user_id.encode("utf-8")).hexdigest()


def _data_root() -> Path:
    root = Path("data")
    if root.is_symlink():
        raise AccountDeletionGateError("Account-deletion data directory is redirected")
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def _directory(name: str) -> Path:
    root = _data_root()
    path = root / "account_deletions" / name
    deletion_root = root / "account_deletions"
    if deletion_root.is_symlink() or path.is_symlink():
        raise AccountDeletionGateError("Account-deletion coordination directory is redirected")
    deletion_root.mkdir(mode=0o700, exist_ok=True)
    path.mkdir(mode=0o700, exist_ok=True)
    if path.resolve().parent != deletion_root.resolve():
        raise AccountDeletionGateError("Account-deletion coordination directory is redirected")
    return path


class AccountWriteLock:
    def __init__(self, user_id: str):
        lock_dir = _directory("locks")
        self.path = lock_dir / f"{_account_key(user_id)}.lock"
        if self.path.is_symlink():
            raise AccountDeletionGateError("Account write lock is redirected")
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            self._fd = os.open(self.path, flags, 0o600)
        except OSError as error:
            raise AccountDeletionGateError("Could not open account write lock") from error
        self._held = False
        if os.name == "nt":
            if os.fstat(self._fd).st_size == 0:
                os.write(self._fd, b"\0")
                os.fsync(self._fd)

    def acquire(self, *, exclusive: bool, timeout: float = 0) -> None:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    os.lseek(self._fd, 0, os.SEEK_SET)
                    msvcrt.locking(self._fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
                    fcntl.flock(self._fd, mode | fcntl.LOCK_NB)
                self._held = True
                return
            except OSError as error:
                busy = error.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}
                if not busy:
                    self.close()
                    raise AccountDeletionGateError("Could not acquire account write lock") from error
                if time.monotonic() >= deadline:
                    self.close()
                    raise TimeoutError("Account has active requests; retry deletion")
                time.sleep(min(0.05, max(0, deadline - time.monotonic())))

    def release(self) -> None:
        if not self._held:
            return
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(self._fd, 0, os.SEEK_SET)
                msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fd, fcntl.LOCK_UN)
        except OSError as error:
            raise AccountDeletionGateError("Could not release account write lock") from error
        finally:
            self._held = False
            os.close(self._fd)

    def close(self) -> None:
        if self._held:
            self.release()
        else:
            os.close(self._fd)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()


class AccountRequestLockMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        released = False

        def release():
            nonlocal released
            if released:
                return
            released = True
            state = scope.get("state")
            lock = state.pop("account_write_lock", None) if isinstance(state, dict) else None
            if lock is not None:
                lock.release()

        try:
            await self.app(scope, receive, send)
        finally:
            release()


def account_state_path(user_id: str) -> Path:
    return _directory("states") / f"{_account_key(user_id)}.json"


def helper_cleanup_directory() -> Path:
    return _directory("helper_requests")


def read_account_state(user_id: str) -> dict | None:
    path = account_state_path(user_id)
    if path.is_symlink():
        raise AccountDeletionGateError("Account deletion state is redirected")
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, UnicodeError) as error:
        raise AccountDeletionGateError("Account deletion state is unreadable") from error
    if (
        not isinstance(value, dict)
        or set(value) != {"job_id", "status"}
        or not isinstance(value["job_id"], str)
        or not value["job_id"]
        or value["status"] not in {"pending", "completed", "needs_review"}
    ):
        raise AccountDeletionGateError("Account deletion state is invalid")
    return value


def account_is_blocked(user_id: str) -> bool:
    return read_account_state(user_id) is not None


def write_account_state(user_id: str, job_id: str, status: str = "pending") -> None:
    if status not in {"pending", "completed", "needs_review"}:
        raise AccountDeletionGateError("Invalid account deletion state")
    path = account_state_path(user_id)
    if path.is_symlink():
        raise AccountDeletionGateError("Account deletion state is redirected")
    current = read_account_state(user_id)
    if current and current["job_id"] != job_id:
        raise AccountDeletionGateError("A different account deletion job is already active")
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as file:
            json.dump({"job_id": job_id, "status": status}, file)
            file.flush()
            os.fsync(file.fileno())
        if temporary.is_symlink():
            raise AccountDeletionGateError("Temporary deletion state is redirected")
        os.replace(temporary, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()


def clear_pending_account_state(user_id: str, job_id: str) -> None:
    path = account_state_path(user_id)
    current = read_account_state(user_id)
    if current is None:
        return
    if current["job_id"] != job_id or current["status"] != "pending":
        raise AccountDeletionGateError("Account deletion state cannot be cleared")
    path.unlink()


def clear_unstarted_account_state(user_id: str, job_id: str) -> None:
    path = account_state_path(user_id)
    current = read_account_state(user_id)
    if current is None:
        return
    if current["job_id"] != job_id or current["status"] not in {"pending", "needs_review"}:
        raise AccountDeletionGateError("Account deletion state cannot be cleared")
    path.unlink()
