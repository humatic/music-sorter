"""The full-screen display: work in progress above, what needs the user below."""

import collections
import contextlib
import re
import threading
import time

from prompt_toolkit.input import create_input
from prompt_toolkit.keys import Keys
from rich.console import Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from music_sorter.jobs import console

NAMES = {
    Keys.ControlM: "enter",
    Keys.ControlJ: "enter",
    Keys.Up: "up",
    Keys.Down: "down",
    Keys.Left: "left",
    Keys.Right: "right",
    Keys.Home: "home",
    Keys.ControlA: "home",
    Keys.End: "end",
    Keys.ControlE: "end",
    Keys.ControlLeft: "word left",
    Keys.ControlRight: "word right",
    Keys.Delete: "delete",
    Keys.Escape: "escape",
    Keys.ControlH: "backspace",
    Keys.ControlU: "clear",
    Keys.ControlZ: "z",
}
# Alt (Option on a Mac) and a key arrive together, as Escape and that key
ALT = {Keys.Left: "word left", "b": "word left", Keys.Right: "word right", "f": "word right"}


def key_lines(keys, width):
    """[("Enter", "accept"), ...] as lines of instructions, wrapped between the pairs."""
    lines = [Text(no_wrap=True)]
    for key, does in keys:
        if lines[-1] and len(lines[-1]) + len(key) + 1 + len(does) > width:
            lines.append(Text(no_wrap=True))
        lines[-1].append(key, style="bold cyan").append(f" {does}  ")
    return lines


class Screen:
    """Use as a context manager. show() sets what the user sees, key() and text() ask."""

    def __init__(self, work):
        self.work = work  # () -> (panel, its height)
        self.title = lambda: ""
        self.body = Text()
        self.keys = []
        self.message = Text()
        self.overlay = None
        self.typed = collections.deque()

    def __enter__(self):
        self.input = create_input()
        self.raw = self.input.raw_mode()
        self.raw.__enter__()
        self.live = Live(
            get_renderable=self.render, console=console, screen=True, refresh_per_second=8
        )
        self.live.start()
        return self

    def __exit__(self, *exc):
        self.live.stop()
        self.raw.__exit__(*exc)
        self.input.close()

    # ------------------------------------------------------------ drawing
    def render(self):
        if self.overlay:
            return self.overlay
        keys = key_lines(self.keys, console.width - 4)
        work, height = self.work()
        inside = Layout()
        inside.split_column(
            Layout(self.body, name="body"),
            Layout(self.message or Text(" "), name="message", size=1),
            Layout(Group(*keys), name="keys", size=len(keys)),
        )
        whole = Layout()
        whole.split_column(
            Layout(work, name="work", size=height),
            Layout(
                Panel(inside, title=self.title(), title_align="left", border_style="cyan"),
                name="user",
            ),
        )
        return whole

    def room(self):
        """How many lines there are for the body."""
        keys = key_lines(self.keys, console.width - 4)
        return console.height - self.work()[1] - 3 - len(keys)

    def show(self, title, body, keys):
        self.title = title if callable(title) else lambda: title
        self.body, self.keys = body, keys
        self.live.refresh()

    def say(self, text="", style=""):
        self.message = Text(text, style=style, no_wrap=True, overflow="ellipsis")
        self.live.refresh()

    # ------------------------------------------------------------ asking
    def _read(self):
        """Collect what was typed. Returns whether there was anything."""
        pressed = self.input.read_keys()
        for n, press in enumerate(pressed):
            before = pressed[n - 1].key if n else None
            after = pressed[n + 1].key if n + 1 < len(pressed) else None
            if press.key == Keys.Escape and after in ALT:
                continue
            if press.key in (Keys.ControlC, Keys.ControlD) or self.input.closed:
                raise KeyboardInterrupt
            if before == Keys.Escape and press.key in ALT:
                self.typed.append(ALT[press.key])
            elif press.key == Keys.BracketedPaste:
                self.typed.extend(c for c in press.data if c.isprintable())
            elif press.key in NAMES:
                self.typed.append(NAMES[press.key])
            elif not isinstance(press.key, Keys):
                self.typed.append(press.key)
        return bool(pressed)

    def key(self, until=None):
        """Wait for a key. Returns None as soon as until() is true."""
        idle = 0
        while not self.typed:
            if until and until():
                return None
            if self._read():
                idle = 0
                continue
            idle += 1
            if idle == 4:  # an Escape on its own looks like the start of another key
                for press in self.input.flush_keys():
                    if press.key == Keys.Escape:
                        self.typed.append("escape")
            time.sleep(0.03)
        return self.typed.popleft()

    def forget(self):
        """Drop keys typed ahead, so that they don't answer a question not yet seen."""
        self._read()
        self.typed.clear()

    def text(self, question, value=""):
        """Ask for a line of text. Returns None if the user presses Escape."""
        keys = self.keys
        self.keys = [("Enter", "done"), ("Esc", "cancel"), ("←→", "move"), ("Ctrl-U", "clear")]
        at, start = len(value), 0  # where the cursor is, and the first letter in view
        try:
            while True:
                # Keep the cursor in view when it's too long to fit
                room = max(10, console.width - len(question) - 8)
                start = max(min(start, at), at - room)
                line = Text(f"{question}: ", style="bold", no_wrap=True)
                line.append(value[start:at], style="not bold")
                line.append(value[at : at + 1] or " ", style="not bold reverse")
                line.append(value[at + 1 : start + room + 1], style="not bold")
                self.message = line
                self.live.refresh()
                key = self.key()
                if key == "enter":
                    return value.strip()
                if key == "escape":
                    return None
                if key == "backspace":
                    value, at = value[: max(0, at - 1)] + value[at:], max(0, at - 1)
                elif key == "delete":
                    value = value[:at] + value[at + 1 :]
                elif key == "clear":
                    value, at = "", 0
                elif key == "left":
                    at = max(0, at - 1)
                elif key == "right":
                    at = min(len(value), at + 1)
                elif key == "home":
                    at = 0
                elif key == "end":
                    at = len(value)
                elif key == "word left":
                    at = re.search(r"\w*\W*$", value[:at]).start()
                elif key == "word right":
                    at += re.match(r"\W*\w*", value[at:]).end()
                elif len(key) == 1:
                    value, at = value[:at] + key + value[at:], at + 1
        finally:
            self.keys = keys
            self.say()

    def wait(self, message, call):
        """Run something slow, keeping the screen alive. Returns or raises what it does."""
        out = {}

        def work():
            try:
                out["result"] = call()
            except BaseException as e:
                out["error"] = e

        thread = threading.Thread(target=work, daemon=True)
        self.say(message, "cyan")
        thread.start()
        while thread.is_alive():
            self._read()  # so that Ctrl-C works
            thread.join(0.05)
        self.say()
        self.forget()
        if "error" in out:
            raise out["error"]
        return out["result"]

    @contextlib.contextmanager
    def over(self, overlay):
        """Cover the whole screen for a moment."""
        self.overlay = overlay
        self.live.refresh()
        try:
            yield
        finally:
            self.overlay = None
            self.live.refresh()

    def help(self, sections):
        """Two columns, the keys and what they do. Closes on any key."""
        table = Table.grid(padding=(0, 3), expand=True)
        table.add_column(justify="right", style="bold cyan", no_wrap=True)
        table.add_column(ratio=1)
        for name, keys in sections:
            if table.rows and console.height > 27:
                table.add_row()
            table.add_row("", Text(name, style="bold underline"))
            for key, does in keys:
                table.add_row(key, does)
        end = "press any key to go back"
        with self.over(Panel(table, title="Help", subtitle=end, padding=(0, 2))):
            self.key()
