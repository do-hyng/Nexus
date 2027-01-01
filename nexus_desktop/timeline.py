"""What the AIs do, step by step, inside the conversation.

Every client reports the same Step (nexus_terminal.steps), and all three look
alike. Commands, lookups and thoughts in a row share one line that names what
runs right now with the end of its output, and later says how many there were.
A changed file keeps a line of its own and shows its changed lines right away.
A helper is one block that follows the same rules inside.
"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QTextBlockFormat, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QFrame, QPlainTextEdit, QSizePolicy, QTextEdit, QWidget

from nexus_terminal.providers import LABELS
from nexus_terminal.textutil import trim_message
from nexus_terminal.steps import COMMAND, DENIED, EDIT, FAILED, OK, PLAN, READ, RUNNING, SEARCH, STOPPED, THINK, TOOL, UNKNOWN, WEB
from .locales.interface import bind, count_ui, duration, joined, ui
from .locales.notifications import notice
from .theme import C
from .details import token_pair
from .visuals import ActivityRing, Elided, box, button, label, pic, recolor, row, service_label, set_role, wipe

SYMBOLS = {READ: "file", SEARCH: "search", EDIT: "edit", COMMAND: "terminal", WEB: "globe", THINK: "spark", PLAN: "list",
           TOOL: "plug"}
VERBS = {READ: ("읽는 중", "읽음"), SEARCH: ("찾는 중", "검색"), EDIT: ("수정 중", "수정"), COMMAND: ("실행 중", "실행"),
         WEB: ("웹 확인 중", "웹 확인"), THINK: ("생각 중", "생각"), PLAN: ("할 일", "할 일"), TOOL: ("사용 중", "사용")}
# What a client is busy with before a step of its own says more.
ACTIONS = {"read": "파일 확인 중", "write": "파일 변경 중", "command": "명령 실행 요청", "web": "웹 검색 중",
           "asking": "승인 대기 중", "working": "진행 중", "compose_command": "명령 작성 중", "compose_file": "파일 작성 중"}
ALONE = frozenset((EDIT, PLAN))  # never part of a group
PEEK = 3  # lines of a running command's output shown without opening it
OPEN_LINES = 40  # an edit up to this size opens by itself
FEW = 3  # more updates than this in a row become one line in a stored conversation
MANY = 8  # a finished piece of work with more lines than this folds into one


def verb(step):
    if step["state"] == DENIED:
        return ui("실행 안 함")
    if step["kind"] == EDIT and step["state"] != RUNNING:
        return ui({"add": "새 파일", "delete": "삭제"}.get(step["change"], "수정"))
    return ui(VERBS[step["kind"]][step["state"] != RUNNING])


def headline(step):
    """What a step is about, in one line."""
    if step["kind"] == THINK:
        return " ".join(step["output"].split())[:200]
    if step["kind"] == PLAN:
        return next((text for state, text in step["items"] if state == "active"), "")
    return step["title"].split("\n")[0]


def remark(step):
    """The short result at the end of a line."""
    parts = []
    if step["state"] == DENIED:
        parts.append(ui("거부됨"))
    elif step["state"] == STOPPED:
        parts.append(ui("중지됨"))
    elif step["state"] == UNKNOWN:
        parts.append(ui("결과 확인 안 됨"))
    elif step["state"] == FAILED:
        parts.append(ui("실패 · 코드 {code}", code=step["code"]) if step["code"] else ui("실패"))
    elif step["kind"] == SEARCH and step["code"] == 1:
        parts.append(ui("결과 없음"))
    if step["kind"] == PLAN:
        parts.append(ui("{done}/{total} 완료", done=sum(s == "done" for s, _ in step["items"]), total=len(step["items"])))
    if step["kind"] == READ and step["state"] == OK and step["count"]:
        parts.append(count_ui(step["count"], "1줄", "{num}줄"))
    if step.get("seconds", 0) >= 1:
        parts.append(duration(step["seconds"]))
    return joined(parts)


def summary(steps):
    """One line for a finished piece of work: what kind of steps, and how many."""
    ran = [s for s in steps if s["state"] == OK or
           (s["kind"] == COMMAND and s["state"] == FAILED and s["code"] is not None)]
    count = {kind: [s for s in ran if s["kind"] == kind] for kind in SYMBOLS}
    files = {name for s in count[EDIT] for name in s["title"].split(", ")}
    parts = [(len(count[COMMAND]), "명령 1개 실행", "명령 {num}개 실행"), (len(files), "파일 1개 수정", "파일 {num}개 수정"),
             (len({name for s in count[READ] for name in s["title"].split(", ")}), "파일 1개 읽음", "파일 {num}개 읽음"),
             (len(count[SEARCH]), "검색 1회", "검색 {num}회"), (len(count[WEB]), "웹 확인 1회", "웹 확인 {num}회"),
             (len(count[TOOL]), "도구 1회 사용", "도구 {num}회 사용")]
    named = [count_ui(n, one, many) for n, one, many in parts if n]
    states = {s["state"] for s in steps}
    return joined(named or [ui("생각") if count[THINK] else ui("할 일") if count[PLAN] else ui("실패") if FAILED in states
                            else ui("중지됨") if STOPPED in states else ui("결과 확인 안 됨") if UNKNOWN in states else ui("실행 안 함")])


def refusals(steps):
    """The commands that did not run. A failed one is marked on its own line: agents often try something
    else afterwards, so a number here would read as if the whole work had failed."""
    refused = sum(s["state"] == DENIED for s in steps)
    return count_ui(refused, "거부 1개", "거부 {num}개") if refused else ""


def tint(step):
    """The color of a step's symbol: green and red tell how a command ended."""
    return "bad" if step["state"] == FAILED else "good" if step["kind"] == COMMAND and step["state"] == OK else "muted"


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
        self.document().setDocumentMargin(8)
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
    MARKS = {"done": ("check", "good"), "active": ("right", "text"), "todo": ("circle", "muted"),
             "failed": ("close", "bad")}

    def __init__(self, items=()):
        super().__init__()
        self.lines = box(self, (0, 2, 0, 2), 5)
        self.show_items(items)

    def show_items(self, items):
        wipe(self.lines)
        for state, text in items:
            line = row(spacing=8)
            symbol, color = self.MARKS.get(state, self.MARKS["todo"])
            line.addWidget(pic(symbol, 14, color), 0, Qt.AlignmentFlag.AlignTop)
            line.addWidget(label(text, "medium" if state == "active" else "desc", True), 1)
            self.lines.addLayout(line)


class Line(QWidget):
    """A clickable line with a body that is only built when it is opened."""

    def __init__(self, symbol):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.lay = box(self, 0, 4)
        self.head = button("", "step")
        self.head.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.head.setFixedHeight(28)
        line = row(self.head, (6, 0, 6, 0), 8)
        self.symbol = pic(symbol, 15, "muted")
        self.verb = label("", "stepVerb")
        self.title = Elided("", "stepTitle", self.head)
        self.plus, self.minus = label("", "plus"), label("", "minus")
        self.note = label("", "small")
        self.arrow = pic("right", 12, "muted")
        keep = self.arrow.sizePolicy()
        keep.setRetainSizeWhenHidden(True)  # the notes of all lines end at the same edge
        self.arrow.setSizePolicy(keep)
        for part, stretch in ((self.symbol, 0), (self.verb, 0), (self.title, 1), (self.plus, 0), (self.minus, 0),
                              (self.note, 0), (self.arrow, 0)):
            line.addWidget(part, stretch, Qt.AlignmentFlag.AlignVCenter)
        self.head.clicked.connect(self.toggle)
        self.lay.addWidget(self.head)
        self.peek = None
        self.body = None
        self.opened = False

    def show_peek(self, step):
        """The end of what a running command says. A finished one is quiet until somebody opens it."""
        lines = [line for line in step["output"].split("\n") if line.strip()][-PEEK:] if (
            step and step["kind"] == COMMAND and step["state"] == RUNNING and not self.opened) else []
        if lines and self.peek is None:
            self.peek = label("", "peek")
            self.peek.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self.peek.setContentsMargins(29, 0, 6, 4)
            self.lay.insertWidget(1, self.peek)
        if self.peek is not None:
            self.peek.setText("\n".join(line.replace("\t", "    ")[:300] for line in lines))
            self.peek.setVisible(bool(lines))

    def set_symbol(self, name, color="muted"):
        if (self.symbol.property("artname"), self.symbol.property("artcolor")) != (name, color):
            self.symbol.setProperty("artname", name)
            recolor(self.symbol, color)

    def describe(self, word, title, note, added=0, removed=0):
        bind(self.verb, "text", word)
        self.title.set_full(title)
        bind(self.note, "text", note)
        self.note.setVisible(bool(note))
        for part, sign, number in ((self.plus, "+", added), (self.minus, "−", removed)):
            part.setText(f"{sign}{number:,}")
            part.setVisible(bool(number))
        self.head.setAccessibleName(" ".join(filter(None, (str(word), title, str(note)))))

    def can_open(self):
        return False

    def build(self):
        raise NotImplementedError

    def toggle(self):
        self.expand(not self.opened)

    def expand(self, opened):
        opened = opened and self.can_open()
        self.opened = opened
        self.arrow.setProperty("artname", "down" if opened else "right")
        self.arrow.update()
        if opened and self.body is None:
            self.body = self.build()
            self.lay.addWidget(self.body)
        if self.body is not None:
            self.body.setVisible(opened)

    def refresh_arrow(self):
        self.arrow.setVisible(self.can_open())
        self.head.setCursor(Qt.CursorShape.PointingHandCursor if self.can_open() else Qt.CursorShape.ArrowCursor)


class StepLine(Line):
    def __init__(self, step, provider, *, unfold=False):
        super().__init__(SYMBOLS[step["kind"]])
        self.provider, self.touched, self.unfold = provider, False, unfold
        self.head.clicked.connect(lambda: setattr(self, "touched", True))
        self.update_step(step)

    def update_step(self, step):
        self.step = step
        done = step["state"] in (OK, RUNNING)
        self.describe(verb(step), headline(step), remark(step), step["added"] * done, step["removed"] * done)
        self.set_symbol(SYMBOLS[step["kind"]], tint(step))
        set_role(self.note, {FAILED: "navBad", DENIED: "navWarn"}.get(step["state"], "small"))
        self.refresh_arrow()
        self.show_peek(step)
        if self.body is not None:
            if step["kind"] == EDIT:
                self.body.setVisible(self.opened and self.can_open())
            self.fill()
        elif (self.unfold and not self.touched and step["kind"] == EDIT and step["state"] not in (FAILED, DENIED)
              and 0 < len(step["diff"]) <= OPEN_LINES):
            self.expand(True)

    def expand(self, opened):
        super().expand(opened)
        self.show_peek(self.step)

    def can_open(self):
        step = self.step
        return bool(step["output"] or step["diff"] or step["items"] or "\n" in step["title"] or len(step["title"]) > 90)

    def build(self):
        self.command = self.code = self.plan = None
        body = QWidget()
        self.parts = box(body, (29, 0, 6, 4), 5)
        self.body = body
        self.fill()
        return body

    def fill(self):
        step = self.step
        if step["kind"] == PLAN:
            if self.plan is None:
                self.plan = PlanView()
                self.parts.addWidget(self.plan)
            self.plan.show_items(step["items"])
            return
        long_title = step["kind"] != THINK and ("\n" in step["title"] or len(step["title"]) > 90)
        if long_title and self.command is None:
            self.command = CodeView()
            self.parts.insertWidget(0, self.command)
            self.command.show_text(step["title"])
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
        super().__init__("layers")
        self.provider, self.order, self.steps, self.rows = provider, [], {}, {}
        for step in steps:
            self.add(step)

    def add(self, step):
        if step["id"] not in self.steps:
            self.order.append(step["id"])
        self.steps[step["id"]] = step
        steps = [self.steps[i] for i in self.order]
        live = self.live = next((s for s in reversed(steps) if s["state"] == RUNNING), None)
        refused = refusals(steps)
        kinds = {s["kind"] for s in steps}
        self.set_symbol(SYMBOLS[live["kind"]] if live else SYMBOLS[kinds.pop()] if len(kinds) == 1 else "layers")
        if live:
            number = count_ui(len(steps), "1개", "{num}개")
            self.describe(verb(live), headline(live), joined([number, refused]) if refused else number)
        else:
            self.describe(summary(steps), "", refused)
        set_role(self.note, "navWarn" if refused else "small")
        self.refresh_arrow()
        self.show_peek(live)
        if self.body is not None:
            self.place(step)

    def expand(self, opened):
        super().expand(opened)
        self.show_peek(self.live)

    def can_open(self):
        return bool(self.order)

    def build(self):
        body = QWidget()
        self.inner = box(body, (21, 0, 0, 0), 0)
        for ident in self.order:
            self.place(self.steps[ident])
        return body

    def place(self, step):
        if step["id"] in self.rows:
            self.rows[step["id"]].update_step(step)
        else:
            self.rows[step["id"]] = StepLine(step, self.provider)
            self.inner.addWidget(self.rows[step["id"]])


class Work(QFrame):
    """The steps between two messages. A long one folds into one line when the turn is over."""
    grown = Signal()

    def __init__(self, provider, *, folded=False):
        super().__init__()
        self.setObjectName("message")
        self.provider, self.folded = provider, folded
        self.steps, self.lines, self.last = {}, {}, None
        self.lay = box(self, 0, 0)
        self.head = Line("layers")
        self.head.can_open = lambda: True
        self.head.build = self.build
        self.lay.addWidget(self.head)
        self.rows = QWidget()
        self.inner = box(self.rows, 0, 0)
        self.lay.addWidget(self.rows)
        self.built = not folded
        self.rows.setVisible(not folded)
        self.head.setVisible(folded)

    def build(self):
        """A stored conversation can hold thousands of steps. Create a line only when somebody looks."""
        if not self.built:
            self.built = True
            for step in self.steps.values():
                self.place(step)
        return self.rows

    def add(self, step):
        self.steps[step["id"]] = step
        if self.built:
            self.place(step)
        self.describe()
        self.grown.emit()

    def place(self, step):
        ident = step["id"]
        line = self.lines.get(ident)
        if isinstance(line, Bundle):
            line.add(step)
        elif line:
            line.update_step(step)
        elif step["kind"] not in ALONE and (isinstance(self.last, Bundle)
                                            or self.last and self.last.step["kind"] not in ALONE):
            previous = self.last
            if not isinstance(previous, Bundle):
                bundle = Bundle(self.provider, [previous.step])
                self.inner.replaceWidget(previous, bundle)
                previous.hide()
                previous.deleteLater()
                self.lines[previous.step["id"]] = self.last = bundle
                if previous.opened:  # what somebody is reading stays open
                    bundle.expand(True)
                    bundle.rows[previous.step["id"]].expand(True)
            self.last.add(step)
            self.lines[ident] = self.last
        else:
            line = self.lines[ident] = self.last = StepLine(step, self.provider, unfold=not self.folded)
            self.inner.addWidget(line)

    def describe(self):
        if not self.folded:
            return
        steps = list(self.steps.values())
        added, removed = (sum(s[k] for s in steps if s["state"] == OK) for k in ("added", "removed"))
        refused = refusals(steps)
        self.head.describe(summary(steps), "", refused, added, removed)
        role = "navWarn" if refused else "small"
        if self.head.note.objectName() != role:
            set_role(self.head.note, role)
        self.head.refresh_arrow()

    def length(self):
        """How many lines the steps take, whether or not those lines exist yet."""
        steps = list(self.steps.values())
        return sum(s["kind"] in ALONE or not i or steps[i - 1]["kind"] in ALONE for i, s in enumerate(steps))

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


class Notes(QFrame):
    """What an AI said on the way to its answer, in one line. The texts are drawn only when somebody looks."""

    def __init__(self, provider, texts, draw):
        super().__init__()
        self.setObjectName("message")
        self.head = Line("layers")
        self.head.can_open = lambda: True
        self.head.build = self.build
        self.texts, self.draw = texts, draw
        box(self, 0, 0).addWidget(self.head)
        self.head.head.layout().insertWidget(1, service_label(provider, role="stepVerb"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.head.describe(count_ui(len(texts), "진행 상황 1개", "진행 상황 {num}개"), "", "")
        self.head.refresh_arrow()

    def build(self):
        body = QWidget()
        lay = box(body, (29, 6, 0, 6), 14)
        for text in self.texts:
            lay.addWidget(self.draw(text))
        return body


def meeting_text(outcome):
    """Show the participant’s public words and translate the final control line."""
    speech = outcome["speech"]
    body, _, last = speech.rstrip().rpartition("\n")
    key, _, value = last.partition(":")
    value = value.strip().lower()
    if outcome.get("role") == "회의 · 상호 검토" and key.upper() == "REPLY":
        if value == "none":
            return body.rstrip() or ui("추가 답변 요청 없음")
        peers = [p.strip() for p in value.split(",")]
        if all(p in LABELS for p in peers):
            last = ui("추가 답변 요청 · {names}", names=", ".join(LABELS[p] for p in peers))
    elif outcome.get("role") == "회의 · 결과 검증" and key.upper() == "VERDICT":
        result = {"pass": "검증 통과", "issue": "문제 발견", "unknown": "검증 불확실"}.get(value)
        if result:
            last = ui(result)
    return "\n".join(filter(None, (body, last)))


class HelperWork(Work):
    """A helper beside the main agent: one line that follows it, and its own steps inside."""

    def __init__(self, provider, role, using=""):
        super().__init__(provider, folded=True)
        self.inner.setContentsMargins(21, 0, 0, 0)  # inside its line, like the steps of a group
        if using:  # the main AI may have picked it, so say what works here
            self.using = label(using, "small", True)
            self.using.setContentsMargins(6, 2, 6, 4)
            self.inner.addWidget(self.using)
        self.since = self.waiting = self.outcome = None
        self.tokens = None
        self.ring = ActivityRing()
        self.ring.set_service(provider)
        self.who = service_label(provider, ui("{client} · {role}", client=LABELS[provider], role=ui(role)), "stepVerb")
        line = self.head.head.layout()
        line.insertWidget(0, self.ring, 0, Qt.AlignmentFlag.AlignVCenter)
        line.insertWidget(2, self.who, 0, Qt.AlignmentFlag.AlignVCenter)
        self.head.symbol.hide()
        self.head.can_open = lambda: bool(self.steps or using or self.tokens and self.tokens.text())
        self.show_state("queued")

    def show_state(self, state):
        if state == "running" and self.since is None:
            self.since = time.monotonic()
        self.ring.set_state(state == "running", False)
        self.waiting = ui("진행 중") if state == "running" else ui("차례 대기 중")
        self.describe()

    def act(self, action):
        """A question to the user and a long text come before the step that was there earlier."""
        if action in ACTIONS and (not self.steps or action in ("asking", "compose_command", "compose_file")):
            self.waiting = ui(ACTIONS[action])
            self.describe()
        elif action == "working":  # the user has answered
            self.waiting = None
            self.describe()

    def add(self, step):
        self.waiting = None
        super().add(step)

    def tick(self, now):
        if self.since is not None and self.outcome is None:
            bind(self.head.note, "text", duration(now - self.since))
            self.head.note.show()

    def show_tokens(self, answer):
        # Keep the collapsed summary readable even with long file names and large counters.
        pair = token_pair([answer], answer.get("direction") if self.outcome is None else None)
        if pair and self.tokens is None:
            self.tokens = label("", "small")
            self.tokens.setContentsMargins(6, 2, 6, 4)
            self.inner.insertWidget(int(hasattr(self, "using")), self.tokens)
        if self.tokens is not None:
            bind(self.tokens, "text", pair)
            self.tokens.setVisible(bool(pair))
            bind(self.head.head, "accessibleDescription", pair)
            self.head.refresh_arrow()

    def describe(self):
        steps = list(self.steps.values())
        if self.outcome is not None:
            self.settle()
        elif self.waiting or not steps:
            self.head.describe(self.waiting or ui("진행 중"), "", "")
            self.head.show_peek(None)
        else:
            step = next((s for s in reversed(steps) if s["state"] == RUNNING), steps[-1])
            self.head.describe(verb(step), headline(step), "")
            self.head.show_peek(step)
        self.tick(time.monotonic())
        self.head.refresh_arrow()

    def finish(self, outcome):
        """``outcome`` is what the conversation keeps: ok, elapsed, reason and the number of files."""
        self.outcome = outcome
        if isinstance(outcome.get("speech"), str) and outcome["speech"]:
            speech = label(meeting_text(outcome), "normal", True)
            speech.setTextFormat(Qt.TextFormat.PlainText)
            speech.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            speech.setContentsMargins(6, 4, 8, 8)
            self.inner.addWidget(speech)
            self.head.can_open = lambda: True
        self.show_tokens(outcome)
        self.ring.set_state(False, False)
        self.ring.hide()
        self.head.set_symbol(*(("warning", "warn") if outcome.get("state") == "limited" else ("check", "good") if outcome["ok"] else ("close", "bad")))
        self.head.symbol.show()
        self.describe()

    def settle(self):
        outcome, steps = self.outcome, list(self.steps.values())
        done = [s for s in steps if s["kind"] == EDIT and s["state"] == OK]
        parts = [summary(steps)] if steps else []
        if outcome.get("files") and not done:
            parts.append(count_ui(outcome["files"], "변경 파일 1개", "변경 파일 {num}개"))
        limited = outcome.get("state") == "limited"
        state = (ui("일부 제한") if limited else ui("완료")) if outcome["ok"] else ui("끝내지 못함") if outcome.get("state") == "failed" else ui("중지됨")
        refused = refusals(steps)
        note = [*([refused] if refused else []), duration(outcome["elapsed"])]
        self.head.describe(joined([state, *parts]), notice(outcome.get("reason", "")), joined(note),
                           sum(s["added"] for s in done), sum(s["removed"] for s in done))
        set_role(self.head.note, "navBad" if not outcome["ok"] else "navWarn" if refused or limited else "small")
        self.head.show_peek(None)


class Draft(QFrame):
    """The answer while it is being written. The finished message takes its place."""

    def __init__(self, provider, size):
        super().__init__()
        self.setObjectName("message")
        self.provider = provider
        lay = box(self, 0, 4)
        head = row(spacing=8)
        head.addWidget(service_label(provider))
        head.addWidget(label(ui("작성 중"), "desc"))
        head.addStretch()
        lay.addLayout(head)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setStyleSheet(f"font-size:{size}px;")
        self.view.document().setDocumentMargin(1)
        bind(self.view, "accessibleName", ui("작성 중인 답변"))
        lay.addWidget(self.view)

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
