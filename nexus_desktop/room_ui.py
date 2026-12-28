"""Opt in to sharing context between the AIs working in one chat."""
from PySide6.QtWidgets import QPlainTextEdit

from .engine import ROOM_NOTE_LIMIT
from .locales.interface import ui
from .visuals import Dialog, Switch, box, button, frame, label, row, set_role


class RoomDialog(Dialog):
    def __init__(self, owner, room, history, *, missing=False):
        super().__init__(owner)
        self.setWindowTitle(ui("공용 대화"))
        self.resize(520, 426)
        layout = box(self, (24, 20, 24, 20), 12)
        header = row(spacing=10)
        header.addWidget(label(ui("공용 대화"), "head"), 1)
        self.share = Switch(ui("이 대화에서 공유"), room["enabled"])
        header.addWidget(self.share)
        layout.addLayout(header)
        if missing:
            layout.addWidget(label(ui("공용 대화 설정을 읽지 못해 공유를 껐습니다. 저장하면 지금 보이는 설정이 이전 설정을 대체합니다."), "warning", True))
        layout.addWidget(label(ui("켜면 선택한 메인 AI와 작업을 맡은 도우미에게 이 대화의 고정 지침과 관련 대화 내용, 작업 결과를 보냅니다."),
                               "desc", True))
        scope = (ui("메인 AI는 이 대화에 저장된 기록을 검색할 수 있습니다.") if history else
                 ui("전체 기록이 꺼져 있어 이전 대화는 최근 요약만 공유할 수 있습니다. 전체 기록은 검색할 수 없습니다."))
        self.history = label(scope, "desc", True)
        layout.addWidget(self.history)
        title = row(spacing=8)
        title.addWidget(label(ui("고정 지침"), "strong"), 1)
        self.count = label("", "small")
        title.addWidget(self.count)
        layout.addLayout(title)
        field = frame("card")
        self.note = QPlainTextEdit()
        self.note.setAccessibleName(ui("고정 지침"))
        self.note.setPlaceholderText(ui("이 대화에서 AI들이 함께 따를 지침을 입력하세요."))
        self.note.setTabChangesFocus(True)
        self.note.setPlainText(room["note"])
        box(field, 8).addWidget(self.note)
        layout.addWidget(field, 1)
        layout.addWidget(label(ui("고정 지침은 첫 메시지를 보낸 뒤부터 저장됩니다. 공유를 꺼도 남으므로 삭제하려면 지침을 지우고 저장하세요."), "desc", True))
        actions = row(spacing=10)
        self.clear = button(ui("지침 지우기"), "flat")
        self.clear.clicked.connect(self.note.clear)
        actions.addWidget(self.clear)
        actions.addStretch()
        cancel = button(ui("취소"), "outline")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.apply = button(ui("저장"), "primary")
        self.apply.clicked.connect(self.accept)
        actions.addWidget(self.apply)
        layout.addLayout(actions)
        self.note.textChanged.connect(self.update_count)
        self.update_count()

    def value(self):
        # PlainText replaces non-breaking spaces. Keep the user's exact spacing.
        return {"enabled": self.share.isChecked(), "note": self.note.document().toRawText().replace("\u2029", "\n")}

    def update_count(self):
        size = len(self.value()["note"])
        self.count.setText(f"{size:,} / {ROOM_NOTE_LIMIT:,}")
        set_role(self.count, "bad" if size > ROOM_NOTE_LIMIT else "small")
        self.apply.setEnabled(size <= ROOM_NOTE_LIMIT)
        self.clear.setEnabled(size > 0)
