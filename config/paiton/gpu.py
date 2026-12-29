"""Share one AMD GPU between Big and the offline Qwen Image worker."""
from collections import deque
import contextlib
import fcntl
import os
from pathlib import Path
import threading
import time

from runtime import disconnected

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


@contextlib.contextmanager
def waiting_chat():
    """Advertise a waiter until admission or cancellation, even across a cold start."""
    with (ROOT / "chat-waiters").open("a") as waiter:
        fcntl.flock(waiter, fcntl.LOCK_SH)
        yield


def chats_waiting():
    # Probe short-lived shared locks. Crashes cannot leave a stale waiter count.
    with (ROOT / "chat-waiters").open("a") as probe:
        return not try_lock(probe)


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


class ImageQueue:
    """Run image batches in FIFO order, yielding to queued chats after two turns."""

    def __init__(self):
        self.condition = threading.Condition()
        self.pending = deque()
        self.intent = None
        self.streak = 0
        self.resume_seconds = int(os.environ["PAITON_RESUME_SECONDS"])
        self.queue_seconds = int(os.environ["PAITON_QUEUE_SECONDS"])
        self.drain_seconds = int(os.environ["PAITON_DRAIN_SECONDS"])

    @contextlib.contextmanager
    def turn(self, connection):
        # Queue before reading uploads. Only the head can allocate image buffers.
        ticket = object()
        deadline = time.monotonic() + self.queue_seconds
        with self.condition:
            self.pending.append(ticket)
        try:
            with self.condition:
                while True:
                    if disconnected(connection):
                        raise ConnectionAbortedError
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Image queue wait expired")
                    if self.pending[0] is ticket:
                        break
                    self.condition.wait(min(remaining, 1))
            yield
        finally:
            with self.condition:
                self.pending.remove(ticket)
                if not self.pending:
                    if self.intent is not None:
                        self.intent.close()
                        self.intent = None
                    if not chats_waiting():
                        self.streak = 0
                self.condition.notify_all()

    def yield_to_chat(self, connection):
        # Do not signal image demand again until waiting streams have actually
        # been admitted. A timer alone can expire while Big is still loading.
        if self.streak < 2 or not chats_waiting():
            return
        if self.intent is not None:
            self.intent.close()
            self.intent = None
        deadline = time.monotonic() + self.resume_seconds
        while chats_waiting():
            if disconnected(connection):
                raise ConnectionAbortedError
            if time.monotonic() >= deadline:
                raise TimeoutError("Big did not resume within the chat admission window")
            time.sleep(0.1)
        self.streak = 0

    @contextlib.contextmanager
    def workflow(self, connection):
        """Only the current turn may claim the GPU, after validating its input."""
        self.yield_to_chat(connection)
        if self.intent is None:
            intent = (ROOT / "intent").open("a")
            # A concurrent shared intent probe can briefly hold this lock.
            deadline = time.monotonic() + 1
            while not try_lock(intent):
                if time.monotonic() >= deadline:
                    intent.close()
                    raise RuntimeError("Paiton requires a single image worker")
                time.sleep(0.01)
            self.intent = intent
        with (ROOT / "device").open("a") as device:
            deadline = time.monotonic() + self.drain_seconds
            while not try_lock(device):
                if disconnected(connection):
                    raise ConnectionAbortedError
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out draining Big before image generation")
                time.sleep(0.1)
            wait_free()
            if disconnected(connection):
                raise ConnectionAbortedError
            # Failed launches also consume a turn so retries cannot starve Big.
            self.streak = min(2, self.streak + 1)
            yield
