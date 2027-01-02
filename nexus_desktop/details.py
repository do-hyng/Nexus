"""Read-only stage details for current and saved replies."""
from __future__ import annotations

from collections import deque

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QPlainTextEdit

from nexus_desktop.locales.interface import duration, joined, ui
from nexus_terminal.planner import CHAT
from nexus_terminal.providers import LABELS, cache_stats
from nexus_terminal.textutil import public_text
from .engine import model_used
from .usage import reported_tokens
from .visuals import Dialog, Page, box, button, frame, label, row, scroll, service_label


def _counters(answer):
    usage = answer.get("usage")
    return {k: v for k, v in usage.items() if type(v) is int and 0 <= v <= 2**63 - 1} if isinstance(usage, dict) else {}


def _amounts(answer):
    usage = _counters(answer)
    estimate = usage.pop("estimate", 0)
    output = usage.pop("output", None)
    return reported_tokens(answer.get("provider"), usage), output, estimate


def _direction(answer, previous, fallback):
    """Compare one participant with itself, never with a concurrent helper."""
    incoming, output, estimate = _amounts(answer)
    old_input, old_output, old_estimate = _amounts(previous)
    if estimate != old_estimate or (output and output != old_output):
        return "output"
    if incoming is not None and incoming != old_input:
        return "input"
    if output is not None and output != old_output:
        return "output"
    return previous.get("direction", fallback)


class CountUp:
    """A display cursor. Its target only changes when text arrives."""
    def __init__(self, target):
        self.target = target
        self.shown = min(1, target)

    def advance(self):
        gap = self.target - self.shown
        if gap > 0:
            # Make the first few values readable even when a whole paragraph arrives at once.
            self.shown += 1 if self.shown < 4 or gap <= 5 else (gap * 2 + 2) // 3
        return self.shown < self.target


def token_pair(answers, direction=None, *, native=False):
    """One counter while working, both on the finished reply and in usage details.

    ``native``: in the words of the clients, which count in English."""
    inputs, outputs = [], []
    estimate = 0
    for answer in answers:
        incoming, output, extra = _amounts(answer)
        estimate += answer["counter"].shown if direction and "counter" in answer else extra
        if output is not None:
            outputs.append(output)
        if incoming is not None:
            inputs.append(incoming)
    if not direction and not inputs and not outputs and not estimate:
        return ""
    incoming = f"{sum(inputs):,}" if inputs else "—"
    output = f"≈{sum(outputs) + estimate:,}" if estimate else f"{sum(outputs):,}" if outputs else "—"
    if native:
        number = incoming if direction == "input" else output
        return f"{'↑' if direction == 'input' else '↓'} {number} tokens" if number != "—" else ""
    if direction == "input":
        return ui("↑ {incoming} 토큰", incoming=incoming)
    if direction == "output":
        return ui("↓ {outgoing} 토큰", outgoing=output)
    return ui("↑ {incoming} · ↓ {outgoing} 토큰", incoming=incoming, outgoing=output)


def breakdown(answers, direction=None):
    """Weight the cache share by measured input, including cache writes as new input."""
    total = cached = 0
    partial = False
    for answer in answers:
        usage = _counters(answer)
        stats = cache_stats(answer.get("provider"), usage)
        if stats:
            total += stats["total"]
            cached += stats["cached"]
        if not stats or "output" not in usage or usage.get("unmeasured"):
            partial = True
    parts = [token_pair(answers, direction) or ui("정보 없음")]
    if total:
        parts.append(ui("신규 입력 {fresh:,} · 캐시 읽기 {cached:,} ({percent:.1f}%)",
                        fresh=total - cached, cached=cached, percent=100 * cached / total))
    if partial:
        parts.append(ui("일부 정보 없음"))
    return joined(parts)


class Activity:
    """One request in one chat. Each step's last preview is replaced by its final report."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.answers = []
        self.live = {}
        self.direction = None
        self.notes = deque(maxlen=220)
        self.summary = ""

    @property
    def log(self):
        return "\n".join(self.notes)

    def preview(self, data):
        key = data.get("helper")
        previous = self.live.get(key, {})
        current = {k: data.get(k) for k in ("provider", "model", "role", "usage")}
        current["direction"] = self.direction = _direction(current, previous, self.direction)
        estimate = _counters(current).get("estimate")
        counter = previous.get("counter")
        if estimate:
            if counter is None or estimate < counter.target:
                counter = CountUp(estimate)
            else:
                counter.target = estimate
            current["counter"] = counter
        self.live[key] = current

    def count(self, answer, helper=None):
        previous = self.live.pop(helper, {})
        self.direction = _direction(answer, previous, self.direction)
        self.answers.append(answer)
        if answer.get("provider") in LABELS:
            # In particular an older Codex can compact only with its previous model and effort.
            parts = [LABELS[answer["provider"]], ui(answer.get("role") or "답변"),
                     model_used(answer.get("model"), answer.get("effort"))]
            if answer.get("elapsed") is not None:
                parts.append(duration(answer["elapsed"]))
            self.notes.append(joined(list(filter(None, parts))))

    @property
    def tokens(self):
        return token_pair([*self.answers, *self.live.values()])

    def running_tokens(self, native=False):
        return token_pair([*self.answers, *self.live.values()], self.direction, native=native) if self.direction else ""

    def report(self, direction=None):
        groups = {}
        items = [*self.answers, *self.live.values()]
        for a in items:
            key = (a.get("role"), a.get("provider"), a.get("model"))
            groups.setdefault(key, []).append(a)
        title = ui("↑ 전체 입력 (캐시 포함) · ↓ 출력")
        if direction:
            title = ui("전체 입력") if direction == "input" else ui("출력")
        rows = [title, breakdown(items, direction)]
        if direction != "input" and any(_counters(a).get("estimate") for a in self.live.values()):
            rows.append(ui("≈ 표시는 지금까지 받은 내용으로 추정한 출력량입니다. CLI가 사용량을 보내면 교체됩니다."))
        for (role, provider, model), answers in groups.items():
            name = ui("메인 AI") if role == CHAT else ui(role or "답변")
            rows.extend(["", joined([name, LABELS.get(provider, "Nexus"), model or ui("CLI 기본 모델")]),
                         breakdown(answers, direction)])
        return "\n".join(rows)


class RequestUsage(Dialog):
    """A read-only snapshot taken when the user opens the latest request's usage."""
    def __init__(self, parent, activity):
        super().__init__(parent)
        self.setWindowTitle(ui("역할별 토큰 사용량"))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(610, min(470, self.screen().availableGeometry().height() - 70))
        layout = box(self, (22, 18, 22, 18), 12)
        layout.addWidget(label(activity.summary or ui("진행 중"), "strong"))
        self.text = QPlainTextEdit()
        self.text.setObjectName("logs")
        self.text.setReadOnly(True)
        self.text.setAccessibleName(self.windowTitle())
        report = activity.report()
        if activity.log:
            report += "\n\n" + ui("실행 기록") + "\n" + activity.log
        self.text.setPlainText(report)
        layout.addWidget(self.text, 1)
        layout.addWidget(label(ui("각 CLI가 보고한 값입니다. 구독 한도 차감률과는 다를 수 있습니다."), "small", True))
        close = button(ui("닫기"), "primary")
        close.clicked.connect(self.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)


class Details(Dialog):
    def __init__(self, parent, answer, cwd):
        super().__init__(parent)
        self.setWindowTitle(ui("단계 상세"))
        bounds = self.screen().availableGeometry()
        self.setMinimumSize(435, 380)
        self.resize(min(600, bounds.width()-60), min(660, bounds.height()-70))
        name = answer["provider"]
        layout = box(self, (26, 22, 26, 20), 13)
        head = row(spacing=9)
        head.addWidget(service_label(name, role="head"))
        head.addWidget(label(ui(answer["role"]), "medium"))
        head.addStretch()
        if answer.get("elapsed") is not None:
            head.addWidget(label(duration(answer["elapsed"]), "tag"))
        layout.addLayout(head)
        body = Page()
        content = box(body, (0, 2, 9, 4), 14)
        card = frame("row")
        summary = box(card, (0, 0, 2, 15), 8)
        summary.addWidget(label(ui("실행 정보"), "strong"))
        self.values = {}

        def field(key, value, container):
            r = row(spacing=16)
            r.addWidget(label(key, "desc"))
            r.addStretch()
            item = label(str(value), "normal", True)
            item.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            item.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            r.addWidget(item, 1)
            container.addLayout(r)
            self.values[key] = str(value)

        field(ui("모델"), answer.get("model") or ui("정보 없음"), summary)
        field(ui("추론 강도"), answer.get("effort") or ui("정보 없음"), summary)
        content.addWidget(card)
        token_card = frame("message")
        tokens = box(token_card, (0, 0, 2, 8), 8)
        tokens.addWidget(label(ui("이 단계의 토큰 사용량"), "strong"))
        usage = answer.get("usage") or {}
        stats = cache_stats(name, usage)
        if stats:
            for key, title in (("total", ui("전체 입력")), ("fresh", ui("신규 입력")), ("cached", ui("캐시 읽기"))):
                field(title, f"{stats[key]:,}", tokens)
            field(ui("캐시 읽기 비율"), f"{stats['percent']:.1f}%", tokens)
        else:
            tokens.addWidget(label(ui("전체 입력과 캐시 비율을 계산할 정보가 부족합니다."), "muted", True))
        if "write" in usage and name == "claude":
            field(ui("신규 입력 중 캐시 쓰기"), f"{usage['write']:,}", tokens)
        field(ui("출력"), f"{usage['output']:,}" if "output" in usage else ui("정보 없음"), tokens)
        if usage.get("own") or usage.get("unmeasured"):  # an unknown share must not look like none
            known = f"{usage['own']:,}" if usage.get("own") else ""
            field(ui("그중 자체 하위 에이전트"), ui("{known} + 미집계", known=known) if known and usage.get("unmeasured") else known or ui("미집계"), tokens)
        tokens.addWidget(label(ui("각 CLI가 보고한 값입니다. 구독 한도 차감률과는 다를 수 있습니다."), "muted", True))
        content.addWidget(token_card)
        for title, key in ((ui("CLI가 보고한 파일 변경"), "files"), (ui("제한된 도구"), "denials")):
            items = answer.get(key, [])
            if items:
                content.addWidget(label(title, "strong"))
                text = QPlainTextEdit()
                text.setReadOnly(True)
                text.setObjectName("logs")
                text.setFixedHeight(min(150, 37+len(items)*18))
                text.setPlainText("\n".join(public_text(str(f)) for f in items))
                content.addWidget(text)
        content.addStretch()
        layout.addWidget(scroll(body), 1)
        actions = row(spacing=9)
        folder = button(ui("작업 폴더"), "outline", "folder")
        folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(cwd)))
        actions.addWidget(folder)
        actions.addStretch()
        share = button(ui("정보 복사"), "outline", "copy")

        def copy():
            info = [LABELS[name] + " · " + ui(answer["role"])]
            if answer.get("elapsed") is not None:
                info.append(ui("소요 시간  {elapsed}", elapsed=duration(answer["elapsed"])))
            info.extend(f"{key}  {v}" for key, v in self.values.items())
            QApplication.clipboard().setText("\n".join(info))
            share.setText(ui(" 복사됨"))

        share.clicked.connect(copy)
        actions.addWidget(share)
        close = button(ui("닫기"), "primary")
        close.clicked.connect(self.accept)
        actions.addWidget(close)
        layout.addLayout(actions)
