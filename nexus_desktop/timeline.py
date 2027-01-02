"""What the AIs do, step by step, inside the conversation.

Every client reports the same Step (nexus_terminal.steps), and a line words it like that client's own screen does
(phrases.py). Commands, lookups and thoughts in a row share one line that names what runs right now with the end of
its output, and later says how many there were. A changed file keeps a line of its own and shows its changed lines
right away. A helper is one block that follows the same rules inside.
"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QTextBlockFormat, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QFrame, QPlainTextEdit, QSizePolicy, QTextEdit, QWidget

from nexus_terminal.providers import LABELS
from nexus_terminal.textutil import trim_message
from nexus_terminal.steps import COMMAND, DENIED, EDIT, FAILED, OK, PLAN, RUNNING, THINK
from . import phrases
from .locales.interface import Copy, bind, joined, ui
from .locales.notifications import notice
from .theme import C
from .details import token_pair
from .meeting import STEPS, verdict
from .visuals import EDGE, GUTTER, Counted, Elided, Mark, box, button, label, pic, row, service_label, set_role, wipe
from .widgets import Reply, TextView, Voice

MIDDLE = Qt.AlignmentFlag.AlignVCenter
PEEK = 3  # lines of a running command's output shown without opening it
OPEN_LINES = 40  # an edit up to this size opens by itself
MANY = 8  # a finished piece of work with more lines than this folds into one
ENDED = {"codex": "closed", "agy": "dot"}  # the sign before a finished line. Claude Code has none.


class CodeView(QTextEdit):
    """Selectable output or changed lines. Long ones scroll in place."""
    TALLEST = 280

    def __init__(self):
        super().__init__()
        self.setObjectName("code")
        self.setReadOnly(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.document().setDocumentMargin(1)
        self.changes = None
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    def fit(self):
        bar = self.horizontalScrollBar()
        extra = bar.sizeHint().height() if self.document().idealWidth() > self.viewport().width() else 0
        self.setFixedHeight(min(self.TALLEST, int(self.document().size().height()) + 2 + extra))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def wheelEvent(self, event):
        # Scroll the conversation unless there is something to scroll here.
        bar = self.verticalScrollBar()
        down = event.angleDelta().y() < 0
        if bar.value() == (bar.maximum() if down else bar.minimum()):
            event.ignore()
        else:
            super().wheelEvent(event)

    def show_text(self, text):
        self.changes = None
        bar = self.verticalScrollBar()
        follow = bar.value() >= bar.maximum() - 4
        self.setPlainText(text)
        self.fit()
        if follow:
            bar.setValue(bar.maximum())

    def repaint_colors(self):
        """Colors inside a document do not follow the theme by themselves."""
        if self.changes is not None:
            at = self.verticalScrollBar().value()
            self.show_diff(self.changes)
            self.verticalScrollBar().setValue(at)

    def show_diff(self, rows):
        self.changes = rows
        self.clear()
        wide = max((len(str(n)) for _, n, _ in rows if n), default=0)
        cursor = QTextCursor(self.document())
        muted = QTextCharFormat()
        muted.setForeground(QColor(C.muted))
        for i, (sign, number, text) in enumerate(rows):
            block, ink = QTextBlockFormat(), QTextCharFormat()
            ink.setForeground(QColor(C.text if sign in "+-" else C.muted))
            if sign in "+-":
                block.setBackground(QColor(C.added if sign == "+" else C.removed))
            if i:
                cursor.insertBlock(block)
            else:
                cursor.setBlockFormat(block)
            if sign == "@":
                cursor.insertText(" " * wide + ("  ⋯ " + text).rstrip(), muted)
                continue
            cursor.insertText(f"{number or '':>{wide}} " if wide else "", muted)
            cursor.insertText(f"{sign} {text}", ink)
        self.moveCursor(QTextCursor.MoveOperation.Start)
        self.fit()


class PlanView(QWidget):
    """A client's own to-do list."""
    MARKS = {"done": ("check", "good"), "active": ("active", "text"), "todo": ("todo", "muted"), "failed": ("close", "bad")}

    def __init__(self, items=()):
        super().__init__()
        self.lines = box(self, (GUTTER, 0, 0, 2), 3)
        self.show_items(items)

    def show_items(self, items):
        wipe(self.lines)
        for n, (state, text) in enumerate(items):
            line = row(spacing=6)
            corner = label("" if n else "└", "peek")
            corner.setFixedWidth(12)
            line.addWidget(corner, 0, Qt.AlignmentFlag.AlignTop)
            symbol, color = self.MARKS.get(state, self.MARKS["todo"])
            line.addWidget(pic(symbol, 13, color), 0, Qt.AlignmentFlag.AlignTop)
            words = label(text, "strong" if state == "active" else "desc", True)
            words.setProperty("removed", state == "done")
            line.addWidget(words, 1)
            self.lines.addLayout(line)


class Line(QWidget):
    """A line like on a client's screen. What is behind it is only built when somebody opens it."""
    toggled = Signal(bool)

    def __init__(self, provider=""):
        super().__init__()
        self.provider = provider
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.lay = box(self)
        self.head = button("", "step")
        self.head.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.head.setFixedHeight(24)
        line = row(self.head, (EDGE, 0, 6, 0))
        self.mark = Mark(self.head)
        self.verb = Counted("stepVerb")
        self.title = Elided("", "stepTitle", self.head, fit=True)
        self.plus, self.minus = label("", "plus"), label("", "minus")
        self.counts = QWidget()
        sums = row(self.counts, (5, 0, 0, 0))
        for part in (label("(", "stepTitle"), self.plus, self.minus, label(")", "stepTitle")):
            sums.addWidget(part)
        self.note = label("", "stepNote")
        self.note.setContentsMargins(5, 0, 0, 0)
        line.addWidget(self.mark)
        for part in (self.verb, self.title, self.counts, self.note):
            line.addWidget(part, 0, MIDDLE)
        line.addStretch()
        self.head.clicked.connect(self.toggle)
        self.lay.addWidget(self.head)
        self.peek = None
        self.body = None
        self.opened = False

    def show_peek(self, *parts):
        """Keep transient activity in the fixed header so the next line never moves."""
        lines = [line for part in parts for line in part]
        if lines and self.peek is None:
            self.peek = Elided("", "peek", self.head)
            self.peek.setContentsMargins(6, 0, 0, 0)
            self.peek.setMinimumWidth(96)  # A long command must leave room for its output.
            layout = self.head.layout()
            layout.insertWidget(layout.count() - 1, self.peek, 1, MIDDLE)
        if self.peek is not None:
            rows = [line if isinstance(line, Copy) else " ".join(line[:300].expandtabs(4).splitlines()) for line in lines if line]
            self.peek.set_full(joined(rows, around="· {}") if rows else "")
            self.peek.setVisible(bool(rows))

    def follow(self, step):
        """A finished step is quiet until somebody opens it, and an opened one shows all of this inside."""
        if not step or self.opened or step["state"] != RUNNING:
            self.show_peek()
            return
        said = [line for line in step["output"].split("\n") if line.strip()] if step["kind"] == COMMAND else []
        # A row inside an open group already names the command, file or pattern.
        hint = [] if self.title.full else phrases.hint(self.provider, step)
        self.show_peek(hint, said[-PEEK:])

    def describe(self, word, title="", note="", added=0, removed=0, *, role="stepVerb", numbers=True):
        if self.verb.objectName() != role:
            set_role(self.verb, role)
        self.verb.say(word, numbers and self.provider == "claude")
        self.title.setContentsMargins(0 if phrases.tight(self.provider, title) else 5, 0, 0, 0)
        self.title.set_full(title)
        self.title.setVisible(bool(title))
        bind(self.note, "text", f"({note})" if note else "")
        self.note.setVisible(bool(note))
        for part, sign, number in ((self.plus, "+", added), (self.minus, "−", removed)):
            part.setText(f"{sign}{number:,}")
            part.setVisible(bool(number))
        self.minus.setContentsMargins(4 if added else 0, 0, 0, 0)
        self.counts.setVisible(bool(added or removed))
        self.head.setAccessibleName(" ".join(filter(None, (str(word), title, str(note)))))

    def can_open(self):
        return False

    def build(self):
        raise NotImplementedError

    def toggle(self):
        self.expand(not self.opened)

    def expand(self, opened):
        opened = opened and self.can_open()
        self.opened = self.mark.opened = opened
        self.mark.update()
        if opened and self.body is None:
            self.body = self.build()
            self.lay.addWidget(self.body)
        if self.body is not None:
            self.body.setVisible(opened)
        self.toggled.emit(opened)

    def refresh_arrow(self):
        self.mark.openable = self.can_open()
        self.mark.update()
        self.head.setCursor(Qt.CursorShape.PointingHandCursor if self.mark.openable else Qt.CursorShape.ArrowCursor)


class StepLine(Line):
    def __init__(self, step, provider, *, unfold=False):
        super().__init__(provider)
        self.touched, self.unfold, self.since = False, unfold, time.monotonic()
        self.head.clicked.connect(lambda: setattr(self, "touched", True))
        self.update_step(step)

    def update_step(self, step):
        self.step = step
        self.show_words()
        self.refresh_arrow()
        self.follow_step()
        if self.body is not None:
            if step["kind"] == EDIT:
                self.body.setVisible(self.opened and self.can_open())
            self.fill()
        elif (self.unfold and not self.touched and step["kind"] == EDIT and step["state"] not in (FAILED, DENIED)
              and 0 < len(step["diff"]) <= OPEN_LINES):
            self.expand(True)

    def show_words(self):
        step, running = self.step, self.step["state"] == RUNNING
        seconds = time.monotonic() - self.since if running else 0
        word, title = phrases.one(self.provider, step, seconds)
        counted = self.provider != "claude" and step["state"] in (OK, RUNNING)
        note = phrases.remark(self.provider, step)
        if running and seconds >= 2 and self.provider != "claude":
            note = phrases.duration(seconds)
        own = step["kind"] == EDIT or running
        self.describe(word, title, note, step["added"] * counted, step["removed"] * counted,
                      role="stepHead" if step["kind"] == EDIT else "stepNow" if running else "stepVerb",
                      numbers=step["kind"] != EDIT)
        set_role(self.note, {FAILED: "navBad", DENIED: "navWarn"}.get(step["state"], "stepNote"))
        color = {FAILED: "bad", DENIED: "warn"}.get(step["state"], "good" if step["kind"] == EDIT and not running else "muted")
        self.mark.show_sign("dot" if own or step["state"] in (FAILED, DENIED) else ENDED.get(self.provider, ""), color, running)

    def tick(self, now):
        if self.step["state"] == RUNNING:
            self.show_words()

    def follow_step(self):
        if change := phrases.change(self.provider, self.step):
            self.show_peek([change])
        else:
            self.follow(self.step)

    def expand(self, opened):
        super().expand(opened)
        self.follow_step()

    def can_open(self):
        step = self.step
        return bool(step["output"] or step["diff"] or step["items"] or "\n" in step["title"] or len(step["title"]) > 90
                    or self.provider == "claude" and step["title"] and step["kind"] not in (EDIT, THINK))

    def build(self):
        self.command = self.code = self.plan = None
        body = QWidget()
        self.parts = box(body, (EDGE + GUTTER, 0, 6, 4), 4)
        self.body = body
        self.fill()
        return body

    def fill(self):
        step = self.step
        if step["kind"] == PLAN:
            if self.plan is None:
                self.plan = PlanView()
                self.plan.lines.setContentsMargins(0, 0, 0, 2)
                self.parts.addWidget(self.plan)
            self.plan.show_items(step["items"])
            return
        long_title = step["kind"] != THINK and ("\n" in step["title"] or len(step["title"]) > 90
                                                or self.provider == "claude" and step["kind"] != EDIT)
        if long_title and self.command is None:
            self.command = CodeView()
            self.parts.insertWidget(0, self.command)
            self.command.show_text("$ " * (step["kind"] == COMMAND) + step["title"])
        elif self.command is not None and step["kind"] == EDIT:
            self.command.show_text(step["title"] if long_title else "")
            self.command.setVisible(long_title)
        if step["kind"] == EDIT and self.code is not None:
            # A new proposal can withdraw its preview without closing this row.
            if not step["diff"] and not step["output"]:
                self.code.show_text("")
                self.code.hide()
            else:
                self.code.show()
        if step["diff"] or step["output"]:
            if self.code is None:
                self.code = CodeView()
                self.parts.addWidget(self.code)
                if step["kind"] == THINK:
                    self.code.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
            if step["diff"] and step["state"] != FAILED:
                self.code.show_diff(step["diff"])
            else:
                self.code.show_text(step["output"])


class Bundle(Line):
    """Several steps in a row, as one line."""

    def __init__(self, provider, steps):
        super().__init__(provider)
        self.order, self.steps, self.rows, self.since = [], {}, {}, {}
        for step in steps:
            self.add(step)

    @property
    def first(self):
        return self.steps[self.order[0]]["kind"]

    def add(self, step):
        if step["id"] not in self.steps:
            self.order.append(step["id"])
            self.since[step["id"]] = time.monotonic()
        self.steps[step["id"]] = step
        running = [s for s in map(self.steps.get, self.order) if s["state"] == RUNNING]
        # While it thinks, the line keeps telling what was done. A running step comes first either way.
        self.live = next((s for s in reversed(running) if s["kind"] != THINK), running[-1] if len(running) == len(self.order) else None)
        self.show_words()
        self.refresh_arrow()
        self.follow(self.live)
        if self.body is not None:
            self.place(step)

    def show_words(self):
        steps, live = [self.steps[i] for i in self.order], self.live
        refused = phrases.refusals(steps)
        words = phrases.doing(self.provider, steps, time.monotonic() - self.since[live["id"]]) if live else phrases.done(self.provider, steps)
        self.describe(words, note=refused, role="stepNow" if live else "stepVerb")
        set_role(self.note, "navWarn" if refused else "stepNote")
        self.mark.show_sign("dot" if live else ENDED.get(self.provider, ""), "muted", bool(live))

    def tick(self, now):
        if self.live:
            self.show_words()

    def expand(self, opened):
        super().expand(opened)
        self.follow(self.live)

    def can_open(self):
        return bool(self.order)

    def build(self):
        body = QWidget()
        self.inner = box(body, (GUTTER, 0, 0, 2))
        for ident in self.order:
            self.place(self.steps[ident])
        return body

    def place(self, step):
        if step["id"] in self.rows:
            self.rows[step["id"]].update_step(step)
        else:
            self.rows[step["id"]] = Row(step, self.provider)
            self.inner.addWidget(self.rows[step["id"]])


class Row(StepLine):
    """A step inside its group. The group counts, so each row names what it did."""

    def show_words(self):
        super().show_words()
        step = self.step
        if self.provider == "claude" and step["kind"] != THINK:
            about = step["title"].split("\n")[0]
            self.describe({"command": phrases.shell(step), "read": "Read", "search": "Search"}[step["kind"]], f"({about})",
                          phrases.remark(self.provider, step), role="stepNow" if step["state"] == RUNNING else "stepVerb", numbers=False)


class TurnFold(Line):
    """Everything on the way to an answer behind one line, as Codex ends a turn. Opened, each piece stands at its own place."""

    def __init__(self, provider, panels, seconds, ended=None):
        super().__init__(provider)
        self.panels = panels
        self.describe(phrases.worked(seconds, ended))
        self.mark.show_sign("closed")
        self.refresh_arrow()
        self.expand(False)

    def can_open(self):
        return True

    def expand(self, opened):
        self.opened = self.mark.opened = opened
        self.mark.update()
        for panel in self.panels:
            panel.setVisible(opened)


class Work(Voice):
    """What happens between two messages. A long one folds into one line when the turn is over."""
    unfolds = False

    def __init__(self, provider, *, folded=False, size=14):
        super().__init__(provider)
        self.provider, self.folded, self.size = provider, folded, size
        self.steps, self.lines, self.last = {}, {}, None
        self.items = {}  # every step and every text in between, in their order
        self.head = Line(provider)
        self.head.can_open = lambda: True
        self.head.build = self.build
        self.lay.addWidget(self.head)
        self.rows = QWidget()
        self.inner = box(self.rows, 0, 4)
        self.lay.addWidget(self.rows)
        self.built = not folded
        self.rows.setVisible(not folded)
        self.head.setVisible(folded)

    def build(self):
        """A stored conversation can hold thousands of steps. Create a line only when somebody looks."""
        if not self.built:
            self.built = True
            for key, item in self.items.items():
                self.place(item) if isinstance(item, dict) else self.write(key, item)
        return self.rows

    def add(self, step):
        self.steps[step["id"]] = self.items[step["id"]] = step
        if self.built:
            self.place(step)
        self.describe()

    def place(self, step):
        ident = step["id"]
        line = self.lines.get(ident)
        if isinstance(line, Bundle):
            line.add(step)
        elif line:
            line.update_step(step)
        elif self.last and phrases.together(self.provider, self.last.first if isinstance(self.last, Bundle) else self.last.step["kind"],
                                            step["kind"]):
            previous = self.last
            if not isinstance(previous, Bundle):
                bundle = Bundle(self.provider, [previous.step])
                bundle.since[previous.step["id"]] = previous.since
                self.inner.replaceWidget(previous, bundle)
                bundle.show()  # Otherwise Qt can lay out an empty row before it shows the replacement.
                previous.hide()
                previous.deleteLater()
                self.lines[previous.step["id"]] = self.last = bundle
                if previous.opened:  # what somebody is reading stays open
                    bundle.expand(True)
                    bundle.rows[previous.step["id"]].expand(True)
            self.last.add(step)
            self.lines[ident] = self.last
        else:
            line = self.lines[ident] = self.last = StepLine(step, self.provider, unfold=self.unfolds or not self.folded)
            self.inner.addWidget(line)

    def describe(self):
        if not self.folded:
            return
        steps = list(self.steps.values())
        added, removed = (sum(s[k] for s in steps if s["state"] == OK) for k in ("added", "removed"))
        refused = phrases.refusals(steps)
        self.head.describe(phrases.done(self.provider, steps), "", refused, added, removed)
        set_role(self.head.note, "navWarn" if refused else "stepNote")
        self.head.mark.show_sign("closed")
        self.head.refresh_arrow()

    def tick(self, now):
        for line in dict.fromkeys(self.lines.values()):
            line.tick(now)

    def length(self):
        """How many lines the steps take, whether or not those lines exist yet."""
        number, first = 0, None
        for item in self.items.values():
            kind = item["kind"] if isinstance(item, dict) else None
            if first is None or kind is None or not phrases.together(self.provider, first, kind):
                number, first = number + 1, kind
        return number

    def unfold(self):
        """A stored conversation reads like it did when it was new."""
        if self.folded and self.length() <= MANY:
            self.folded = False
            self.head.hide()
            self.build().show()

    def fold(self):
        """Groups are short already. Only a very long piece of work becomes a single line."""
        if self.folded or self.length() <= MANY:
            return
        self.folded = True
        self.describe()
        self.head.body = self.rows
        self.head.expand(False)
        self.head.show()


def meeting_text(outcome):
    """Show the participant’s public words and translate the final control line."""
    speech = outcome["speech"]
    body, _, last = speech.rstrip().rpartition("\n")
    key, _, value = last.partition(":")
    value = value.strip().lower()
    step = STEPS.get(outcome.get("role"))
    if step == "review" and key.upper() == "REPLY":
        if value == "none":
            return body.rstrip() or ui("추가 답변 요청 없음")
        peers = [p.strip() for p in value.split(",")]
        if all(p in LABELS for p in peers):
            last = ui("추가 답변 요청 · {names}", names=", ".join(LABELS[p] for p in peers))
    elif step == "verify" and (found := verdict(speech)):
        last = ui({"pass": "검증 통과", "issue": "문제 발견", "unknown": "검증 불확실"}[found])
    return "\n".join(filter(None, (body, last)))


class HelperWork(Work):
    """An AI beside the main one. Folded, one line follows it. Opened, it is that AI's whole screen: its words, its steps
    and the text it writes at the moment."""
    unfolds = True  # its changed lines are open like those of the main AI

    def __init__(self, provider, role, size=14):
        super().__init__(provider, folded=True, size=size)
        self.speaker = None  # the line names it, and the main AI goes on speaking below
        self.inner.setContentsMargins(GUTTER, 2, 0, 4)  # inside its line, like the steps of a group
        self.extra = 0
        self.using = self.tokens = self.draft = None
        self.since = self.waiting = self.outcome = None
        self.writing = ""
        self.texts = {}  # the built ones, by their place among the items
        role = role.removeprefix("회의 · ").removeprefix("Assemble · ")
        self.who = service_label(provider, ui("{client} · {role}", client=LABELS[provider], role=ui(role)), "stepWho")
        self.head.head.layout().insertWidget(1, self.who, 0, MIDDLE)
        self.head.verb.setContentsMargins(6, 0, 0, 0)
        self.head.can_open = lambda: bool(self.items or self.using or self.writing or self.tokens and self.tokens.text())
        self.head.toggled.connect(self.describe)
        self.show_state("queued")

    def fact(self, text):
        """A line about the work itself. It stays above everything the AI says and does."""
        line = label(text, "small", True)
        line.setContentsMargins(EDGE + GUTTER, 0, 6, 0)
        self.inner.insertWidget(self.extra, line)
        self.extra += 1
        return line

    def works_with(self, model):
        if self.using is None:
            self.using = self.fact(model)
            self.head.refresh_arrow()

    def show_state(self, state):
        if state == "running" and self.since is None:
            self.since = time.monotonic()
        self.waiting = "" if state == "running" else ui("차례 대기 중")
        self.head.mark.show_sign("dot", self.provider + "_text", state == "running")
        self.describe()

    def act(self, action):
        """A question to the user comes before whatever it did last."""
        if action in ("asking", "working"):  # working: the user has answered
            self.waiting = ui("승인 대기 중") if action == "asking" else ""
            self.describe()

    def add(self, step):
        self.waiting = ""
        super().add(step)

    def say(self, text):
        """What it says between two steps, and its report at the end."""
        self.draw_draft("")
        key = f"said {len(self.items)}"
        self.items[key] = text
        if self.built:
            self.write(key, text)
        self.waiting = ""
        self.describe()

    def write(self, key, text):
        self.texts[key] = Reply(self.provider, TextView(trim_message(text), self.size))
        self.inner.addWidget(self.texts[key])
        self.last = None  # later steps stand below it

    def unsay(self, number):
        """The report repeats the last messages."""
        for key in [key for key, item in self.items.items() if isinstance(item, str)][-number:] if number else ():
            del self.items[key]
            if text := self.texts.pop(key, None):
                self.inner.removeWidget(text)
                text.hide()
                text.deleteLater()

    def draw_draft(self, text):
        """The words it writes at the moment. Folded, only the last line of them shows."""
        self.writing = text
        if text and self.built:
            if self.draft is None:
                self.draft = Draft(self.provider, self.size)
                self.inner.addWidget(self.draft)
            self.draft.show_text(text)
        elif self.draft is not None:
            self.inner.removeWidget(self.draft)
            self.draft.hide()
            self.draft.deleteLater()
            self.draft = None

    def show_draft(self, text):
        self.draw_draft(text)
        self.waiting = ""
        self.describe()

    def build(self):
        if not self.built:
            super().build()
            self.draw_draft(self.writing)
        return self.rows

    def tick(self, now):
        super().tick(now)
        if self.since is not None and self.outcome is None:
            self.head.note.setText(f"({phrases.duration(now - self.since)})")
            self.head.note.show()

    def show_tokens(self, answer):
        # Keep the folded line readable even with long file names and large counters.
        pair = token_pair([answer], answer.get("direction") if self.outcome is None else None)
        if pair and self.tokens is None:
            self.tokens = self.fact("")
        if self.tokens is not None:
            bind(self.tokens, "text", pair)
            self.tokens.setVisible(bool(pair))
            self.head.head.setAccessibleDescription(pair)
            self.head.refresh_arrow()

    def describe(self):
        if self.outcome is not None:
            self.settle()
        else:
            self.head.describe("")
            self.head.show_peek(*([] if self.head.opened else self.latest()))
            self.tick(time.monotonic())
        self.head.refresh_arrow()

    def latest(self):
        """What the folded line shows of a running AI: its wait, the words it writes or its last step."""
        if self.waiting:
            return [[self.waiting]]
        if self.writing:
            return [[next((line for line in reversed(self.writing.split("\n")) if line.strip()), "")]]
        item = next(reversed(self.items.values()), None)
        if isinstance(item, str):
            return [[item.strip().split("\n")[-1]]]
        if item is None:
            return []
        step = next((s for s in reversed(self.steps.values()) if s["state"] == RUNNING), item)
        word, title = phrases.one(self.provider, step)
        return [[word + " " * (bool(title) and not phrases.tight(self.provider, title)) + title], phrases.hint(self.provider, step)]

    def finish(self, outcome, echo=0):
        """``outcome`` is what the conversation keeps: ok, elapsed, reason and the number of files.

        ``echo``: how many of its last messages the report repeats."""
        self.outcome = outcome
        self.draw_draft("")
        if isinstance(outcome.get("speech"), str) and outcome["speech"]:
            self.unsay(echo)
            self.say(meeting_text(outcome))
        self.show_tokens(outcome)
        self.head.mark.show_sign("dot", "warn" if outcome.get("state") == "limited" else self.provider + "_text" if outcome["ok"] else "bad")
        self.describe()

    def settle(self):
        """The result in the words that Claude Code has for its own agents."""
        outcome, steps = self.outcome, list(self.steps.values())
        done = [s for s in steps if s["kind"] == EDIT and s["state"] == OK]
        used = sum(s["kind"] not in (THINK, PLAN) for s in steps)
        limited = outcome.get("state") == "limited"
        facts = [phrases.count(used, "tool use")] if used else []
        if outcome.get("files") and not done:
            facts.append(phrases.count(outcome["files"], "file") + " changed")
        refused = phrases.refusals(steps)
        facts += [*filter(None, (refused, "partly blocked" if limited and not refused else "")), phrases.duration(outcome["elapsed"])]
        state = "Done" if outcome["ok"] else "Failed" if outcome.get("state") == "failed" else "Interrupted"
        self.head.describe(state, notice(outcome.get("reason", "")), " · ".join(facts),
                           sum(s["added"] for s in done), sum(s["removed"] for s in done), numbers=False)
        set_role(self.head.note, "navBad" if not outcome["ok"] else "navWarn" if refused or limited else "stepNote")
        self.head.show_peek([])


class Draft(Reply):
    """The answer while it is being written. The finished message takes its place."""

    def __init__(self, provider, size):
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setStyleSheet(f"font-size:{size}px;")
        self.view.document().setDocumentMargin(1)
        super().__init__(provider, self.view)
        bind(self.view, "accessibleName", ui("작성 중인 답변"))

    def show_text(self, text):
        text = trim_message(text)
        old = self.view.toPlainText()
        if text.startswith(old):
            cursor = QTextCursor(self.view.document())
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.insertText(text[len(old):])
        else:
            self.view.setPlainText(text)
        self.fit()

    def fit(self):
        doc = self.view.document()
        lines, block = 0, doc.firstBlock()
        while block.isValid():
            lines += max(1, block.layout().lineCount())
            block = block.next()
        self.view.setFixedHeight(lines * self.view.fontMetrics().lineSpacing() + 6)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()
