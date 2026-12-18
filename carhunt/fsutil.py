"""Writing a state file so a reader never sees half of it.

`path.write_text` truncates first and writes second. A process killed in
between (the scheduler's time limit, a pause, a power cut) leaves an empty or
half-written file, and every loader here answers a file it cannot parse with
"nothing yet": an empty seen-list re-queues every old hit, an empty heartbeat
gets a healthy service restarted. Write beside the file, then swap it in.
"""
import contextlib
import json
import os
import pathlib
import time


def write_text_atomic(path, text: str, encoding: str = "utf-8") -> None:
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding=encoding)
    # Windows refuses the swap while another process has the target open
    # (the dashboard or the watchdog reading it); that clears in milliseconds.
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
            time.sleep(0.05 * (attempt + 1))


def read_json(path, default):
    """A state file's content; `default` only when the file does NOT EXIST.

    A file that is there and cannot be read or parsed raises: answering it
    with "nothing yet" lets the next writer replace the history with one row.
    """
    path = pathlib.Path(path)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"{path} is damaged and was left untouched ({e}); "
                         f"repair or restore it before running this again") from e


@contextlib.contextmanager
def locked(path, timeout: float = 30.0):
    """Hold a lock on `<path>.lock` while a state file is read, changed and
    written.

    The atomic swap above stops a half-written file; it does not stop two
    processes each reading the old content and the second erasing what the
    first wrote. The lock is the operating system's (`msvcrt.locking` /
    `fcntl.flock`) on an open handle: it ends when the holder releases it OR
    DIES, so there is no "stale" lock to guess about and nobody ever removes
    a lock another process holds. The lock FILE stays on disk; it is the
    handle that is locked. `TimeoutError` when it cannot be had; the same
    process asking twice for one file also times out.
    """
    lock = pathlib.Path(path)
    lock = lock.with_name(lock.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock, "a+b")
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                _os_lock(fh)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{lock} is held by another process") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            _os_unlock(fh)
    finally:
        fh.close()


if os.name == "nt":
    import msvcrt

    def _os_lock(fh) -> None:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)

    def _os_unlock(fh) -> None:
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass                      # closing the handle releases it anyway
else:
    import fcntl

    def _os_lock(fh) -> None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _os_unlock(fh) -> None:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
