"""Writing a state file so a reader never sees half of it.

`path.write_text` truncates first and writes second. A process killed in
between (the scheduler's time limit, a pause, a power cut) leaves an empty or
half-written file, and every loader here answers a file it cannot parse with
"nothing yet": an empty seen-list re-queues every old hit, an empty heartbeat
gets a healthy service restarted. Write beside the file, then swap it in.
"""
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
