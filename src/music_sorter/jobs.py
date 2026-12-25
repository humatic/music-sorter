"""Identifying files in the background: rate limits, live status and the work queue."""

import collections
import contextlib
import itertools
import queue
import threading
import time

from rich.console import Console, Group
from rich.panel import Panel
from rich.progress_bar import ProgressBar
from rich.table import Table
from rich.text import Text

SLOW = 15  # seconds on one step before it is highlighted
BACKOFF = (1, 2, 5, 10, 30)  # seconds before each new try; the last one repeats
OUTAGE = 4  # failures in a row, by any of the workers, before they all wait
WARN = 30  # seconds: the user is told about outages that last at least this long
GIVE_UP = 600  # seconds without any answer from a service before everything stops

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


def in_background():
    """Whether this is one of the workers, so that nobody is waiting for it."""
    return getattr(_here, "job", None) is not None


class Gate:
    """Spaces out calls to one service. What the user is waiting for goes before the workers.

    A busy service turns down a request now and then, which only delays that request. When
    nothing gets through any more, all the workers wait together, and then only one of them
    tries it, until it works again.
    """

    def __init__(self):
        self.cond = threading.Condition()
        self.free_at = 0.0
        self.taken = False
        self.urgent = 0
        self.why = ""
        self.failures = 0  # in a row
        self.down_since = self.failed_at = self.worked_at = 0.0

    @contextlib.contextmanager
    def turn(self, service, gap=0.0, alone=False):
        """Wait until `gap` seconds after the last call, and for the last call to end if `alone`."""
        urgent = not in_background()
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
            alone = alone or self.out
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

    def worked(self, service):
        with self.cond:
            self.failures = 0
            self.worked_at = time.monotonic()
            notices.pop(f"{service} is down", None)

    @property
    def out(self):
        """Whether the service is out of order, rather than just busy now and then."""
        return self.failures >= OUTAGE

    def failed(self, service, began, problem, asked=0):
        """Note a failure. In an outage, makes everyone wait, longer each time, and returns True.

        Raises Fatal when it has been too long.
        """
        with self.cond:
            if began < (self.failed_at if self.out else self.worked_at):
                return self.out  # it was sent before what we know now, so it says nothing new
            now = time.monotonic()
            if not self.failures:
                self.down_since = now
            self.failures += 1
            self.failed_at = now
            down = now - self.down_since
            if down >= GIVE_UP:
                notices.pop(f"{service} is down", None)
                raise Fatal(
                    f"{service} has not worked for {round(down / 60)} minutes. "
                    f"The last problem: {problem}"
                )
            if not self.out:
                return False
            pause = max(BACKOFF[min(self.failures - OUTAGE, len(BACKOFF) - 1)], asked)
            pause = min(pause, GIVE_UP - down)
            self.hold(pause, "waiting to try again")
            if down + pause >= WARN:
                so_far = f"{down:.0f}s" if down < 60 else f"{down / 60:.0f} min"
                notices[f"{service} is down"] = (
                    f"{service} has not worked for {so_far}. Next try in {pause:.0f}s"
                )
            return True

    def reset(self):
        """Forget past problems, to start afresh."""
        with self.cond:
            self.failures, self.free_at = 0, 0.0


class Job:
    def __init__(self, label):
        self.label = label
        self.now = ("", "", time.monotonic())
        self.spent = collections.Counter()


class Jobs:
    """Runs work(item) -> (entry to review or None, outcome) on a few background threads."""

    def __init__(self, work, workers, counts=lambda: ()):
        self.work = work
        self.counts = counts  # () -> (text, style) pairs to show in the title
        self.todo = queue.PriorityQueue()
        self.order = itertools.count()
        self.lock = threading.Lock()
        self.ready = collections.deque()
        self.slots = [None] * workers  # what each worker is on, in a fixed place on screen
        self.total = self.done = 0
        self.tally = collections.Counter()
        self.spent = collections.Counter()
        self.fatal = None
        self.go = threading.Event()  # cleared when something stops all the work
        self.go.set()
        self.started = time.monotonic()
        for n in range(workers):
            threading.Thread(target=self._run, args=(n,), daemon=True).start()

    def add(self, item, label, first=False):
        with self.lock:
            self.total += 1
        self.todo.put((0 if first else 1, next(self.order), item, label))

    @property
    def busy(self):
        return self.fatal is None and self.done < self.total

    def resume(self):
        """Carry on after everything was stopped."""
        self.fatal = None
        self.go.set()

    def _run(self, slot):
        while True:
            self.go.wait()
            entry = self.todo.get()
            if not self.go.is_set():
                self.todo.put(entry)
                continue
            _, _, item, label = entry
            job = _here.job = Job(label)
            self.slots[slot] = job
            entry = outcome = None
            try:
                entry, outcome = self.work(item)
            except Exception as e:  # raised again on the main thread
                self.go.clear()
                self.fatal = self.fatal or e
            with self.lock:
                self.slots[slot] = None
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

    def panel(self):
        """The work in progress, one fixed row per worker. Returns it with its height."""
        head = Table.grid(padding=(0, 2))
        head.add_row(
            f"Identified {self.done} of {self.total}" if self.total else "Nothing to identify",
            ProgressBar(total=max(self.total, 1), completed=self.done, width=30),
            Text(self.eta(), style="dim"),
        )
        rows = Table.grid(padding=(0, 2), expand=True)
        rows.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        rows.add_column(width=11, style="cyan", no_wrap=True)
        rows.add_column(width=24, style="dim", no_wrap=True, overflow="ellipsis")
        rows.add_column(width=5, justify="right")
        slots = list(self.slots) if self.busy else []
        for job in slots:
            if job is None:
                rows.add_row(Text("-", style="dim"))
                continue
            service, detail, since = job.now
            seconds = time.monotonic() - since
            time_text = Text(f"{seconds:.0f}s", style="yellow" if seconds > SLOW else "dim")
            rows.add_row(Text(job.label), service or "matching", detail, time_text)
        problems = [f"Stopped: {self.fatal}".splitlines()[0]] if self.fatal else []
        problems += list(notices.values())
        title = Text("Working" if slots else "Stopped" if self.fatal else "All files identified")
        for text, style in self.counts():
            if text:
                title.append("  |  ", "dim").append(text, style)
        panel = Panel(
            Group(head, rows) if slots else head,
            title=title,
            title_align="left",
            subtitle=Text(" | ".join(problems), style="yellow") if problems else None,
            subtitle_align="left",
            border_style="yellow" if problems else "dim",
        )
        return panel, len(slots) + 3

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


class Saver:
    """Makes changes to the library in the background, strictly one after another."""

    def __init__(self):
        self.todo = queue.Queue()
        self.now = ""  # what it is busy with
        self.done = 0  # songs added in this run
        threading.Thread(target=self._run, daemon=True).start()

    def add(self, call):
        self.todo.put(call)

    @property
    def busy(self):
        return self.todo.unfinished_tasks > 0

    def _run(self):
        while True:
            call = self.todo.get()
            try:
                call()
            except Exception as e:
                notices["Saving"] = f"Saving failed: {type(e).__name__}: {e}"
            self.now = ""
            self.todo.task_done()
