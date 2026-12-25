"""Identifying files in the background: rate limits, live status and the work queue."""

import collections
import contextlib
import itertools
import queue
import threading
import time

from rich.console import Console, Group
from rich.progress_bar import ProgressBar
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

SLOW = 15  # seconds on one step before it is highlighted

console = Console(highlight=False)
notices = {}  # service -> something the user should know about it
_here = threading.local()


class Fatal(Exception):
    pass


class NetError(Exception):
    pass


@contextlib.contextmanager
def doing(service, detail="", waiting=False):
    """Record what this worker is busy with, and for how long."""
    job = getattr(_here, "job", None)
    if job is None:
        yield
        return
    start = time.monotonic()
    job.now = (service, detail, start)
    try:
        yield
    finally:
        job.spent[service, waiting] += time.monotonic() - start
        job.now = ("", "", time.monotonic())


class Gate:
    """Spaces out calls to one service. The person at the keyboard goes before the workers."""

    def __init__(self):
        self.cond = threading.Condition()
        self.free_at = 0.0
        self.taken = False
        self.urgent = 0
        self.why = ""

    @contextlib.contextmanager
    def turn(self, service, gap=0.0, alone=False):
        """Wait until `gap` seconds after the last call, and for the last call to end if `alone`."""
        urgent = threading.current_thread() is threading.main_thread()
        with self.cond:
            self.urgent += urgent
            try:
                with doing(service, self.why or "waiting its turn", waiting=True):
                    while True:
                        wait = self.free_at - time.monotonic()
                        if wait <= 0 and not self.taken and (urgent or not self.urgent):
                            break
                        self.cond.wait(min(max(wait, 0.02), 0.25))
            finally:
                self.urgent -= urgent
            self.free_at = time.monotonic() + gap
            self.taken = alone
            self.why = ""
        try:
            yield
        finally:
            if alone:
                with self.cond:
                    self.taken = False
                    self.cond.notify_all()

    def hold(self, seconds, why):
        """Make everyone wait, because the service asked us to slow down."""
        with self.cond:
            self.free_at = max(self.free_at, time.monotonic() + seconds)
            self.why = why


class Job:
    def __init__(self, label):
        self.label = label
        self.now = ("", "", time.monotonic())
        self.spent = collections.Counter()


class Jobs:
    """Runs work(item) -> (entry to review or None, outcome) on a few background threads."""

    def __init__(self, work, workers):
        self.work = work
        self.todo = queue.PriorityQueue()
        self.order = itertools.count()
        self.lock = threading.Lock()
        self.ready = collections.deque()
        self.active = []
        self.total = self.done = 0
        self.tally = collections.Counter()
        self.spent = collections.Counter()
        self.fatal = None
        self.started = time.monotonic()
        for _ in range(workers):
            threading.Thread(target=self._run, daemon=True).start()

    def add(self, item, label, first=False):
        with self.lock:
            self.total += 1
        self.todo.put((0 if first else 1, next(self.order), item, label))

    @property
    def busy(self):
        return self.fatal is None and self.done < self.total

    def _run(self):
        while True:
            _, _, item, label = self.todo.get()
            if self.fatal is not None:
                return
            job = _here.job = Job(label)
            with self.lock:
                self.active.append(job)
            entry = outcome = None
            try:
                entry, outcome = self.work(item)
            except Exception as e:  # raised again on the main thread
                self.fatal = self.fatal or e
            with self.lock:
                self.active.remove(job)
                self.spent.update(job.spent)
                if entry is not None:
                    self.ready.append(entry)
                if outcome:
                    self.tally[outcome] += 1
                self.done += 1

    # ------------------------------------------------------------ what is happening
    def eta(self):
        left = self.total - self.done
        if self.done < 3 or not left:
            return ""
        minutes = (time.monotonic() - self.started) / self.done * left / 60
        return f"about {max(1, round(minutes))} min left"

    def _steps(self):
        with self.lock:
            active = list(self.active)
        for job in active:
            service, detail, since = job.now
            yield job.label, service or "matching", detail, time.monotonic() - since

    def line(self):
        """One line, for the bottom of the screen while the user is answering a question."""
        parts = [f"Identified {self.done}/{self.total}", f"{len(self.ready)} waiting for you"]
        parts += [self.eta()] if self.eta() else []
        steps = collections.Counter(service for _, service, _, _ in self._steps())
        if steps:
            parts.append("now: " + ", ".join(f"{s} ({n})" for s, n in steps.items()))
        return " " + " | ".join(parts + list(notices.values()))

    def panel(self):
        """The full picture, shown while there is nothing to review."""
        head = Table.grid(padding=(0, 1))
        head.add_row(
            Spinner("dots"),
            f"Identified {self.done} of {self.total}",
            ProgressBar(total=max(self.total, 1), completed=self.done, width=30),
            Text(self.eta(), style="dim"),
        )
        steps = Table.grid(padding=(0, 2))
        steps.add_column(max_width=50, no_wrap=True, overflow="ellipsis")
        for label, service, detail, seconds in self._steps():
            style = "yellow" if seconds > SLOW else "dim"
            steps.add_row(
                Text("  " + label),
                Text(service, style="cyan"),
                Text(detail, style="dim"),
                Text(f"{seconds:.0f}s", style=style),
            )
        return Group(head, steps, *(Text("! " + n, style="yellow") for n in notices.values()))

    def timings(self):
        """Where the time went, per file. The biggest number is the bottleneck."""
        table = Table(title="Average time per file", title_justify="left", box=None)
        table.add_column("")
        table.add_column("working", justify="right")
        table.add_column("waiting its turn", justify="right", style="dim")
        services = {s for s, _ in self.spent}
        for s in sorted(services, key=lambda s: -self.spent[s, False] - self.spent[s, True]):
            work, wait = self.spent[s, False] / self.done, self.spent[s, True] / self.done
            table.add_row(s, f"{work:.1f}s", f"{wait:.1f}s")
        return table
