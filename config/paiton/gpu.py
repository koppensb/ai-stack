"""One Linux GPU shared by offline Paiton workers and ComfyUI.

ComfyUI holds intent while waiting and rendering. Big drains requests and
releases its exclusive device lock. Image processes take their own shared
device lock so losing the ComfyUI client cannot wake Big during a render.
"""
import contextlib
import fcntl
import os
from pathlib import Path
import time

ROOT = Path("/run/ai-gpu")


def try_lock(handle, mode=fcntl.LOCK_EX):
    try:
        fcntl.flock(handle, mode | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def requested():
    with (ROOT / "intent").open("a") as intent:
        return not try_lock(intent, fcntl.LOCK_SH)


def free_mib():
    # A single discrete AMD card is required. Never guess a card on multi-GPU hosts.
    cards = [p.parent for p in Path("/sys/class/drm").glob("card[0-9]*/device/mem_info_vram_total")
             if int(p.read_text()) >= 30 * 1024**3]
    if len(cards) != 1:
        raise RuntimeError("Expected one AMD GPU with at least 30 GiB and readable DRM VRAM counters")
    total = int((cards[0] / "mem_info_vram_total").read_text())
    used = int((cards[0] / "mem_info_vram_used").read_text())
    if not 0 <= used <= total:
        raise RuntimeError("Invalid DRM VRAM counters")
    return (total - used) // 1024**2


def wait_free(seconds=15):
    minimum = int(os.environ["PAITON_FREE_MIB"])
    deadline = time.monotonic() + seconds
    while (available := free_mib()) < minimum:
        if time.monotonic() >= deadline:
            raise TimeoutError(f"GPU handoff needs {minimum} MiB free, found {available} MiB")
        time.sleep(0.2)
    return available


@contextlib.contextmanager
def workflow():
    """Cover execution and completion cleanup, including failed jobs and native graphs."""
    if os.getenv("PAITON_MANAGED") != "1":
        yield
        return
    with (ROOT / "intent").open("a") as intent, (ROOT / "device").open("a") as device:
        # A concurrent shared intent probe can briefly hold this lock.
        deadline = time.monotonic() + 1
        while not try_lock(intent):
            if time.monotonic() >= deadline:
                raise RuntimeError("Paiton requires a single active ComfyUI workflow")
            time.sleep(0.01)
        deadline = time.monotonic() + 1800
        while not try_lock(device, fcntl.LOCK_SH):
            if time.monotonic() >= deadline:
                raise TimeoutError("Timed out draining Big before ComfyUI execution")
            time.sleep(0.1)
        wait_free()
        yield
