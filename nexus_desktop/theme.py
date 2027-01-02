"""Palette and style sheet. Neutral ink carries the interface; hue marks status and the three services."""
from __future__ import annotations


class Colors:
    PAIRS = {
        "page": ("#FFFFFF", "#1F1F1F"), "nav": ("#F7F7F7", "#171717"),
        "panel": ("#FFFFFF", "#2A2A2A"), "alt": ("#F2F2F2", "#2D2D2D"),
        "pick": ("#E8E8E8", "#363636"), "request": ("#F2F2F2", "#2E2E2E"),
        "text": ("#171717", "#ECECEC"), "sub": ("#484848", "#C2C2C2"),
        "muted": ("#6B6B6B", "#9E9E9E"), "line": ("#E9E9E9", "#343434"),
        "waiting": ("#CF790C", "#F6B951"),
        "edge": ("#D3D3D3", "#4A4A4A"), "focus": ("#858585", "#949494"),
        "accent": ("#171717", "#ECECEC"), "primary": ("#171717", "#F2F2F2"),
        "on_primary": ("#FFFFFF", "#171717"), "hover": ("#3B3B3B", "#D4D4D4"),
        "good": ("#14734F", "#72CDA4"), "bad": ("#B3261E", "#FF9D94"),
        "bad_bg": ("#FDF0EF", "#3D2624"), "warn": ("#835500", "#E8BC6C"),
        "warn_bg": ("#FDF6E7", "#362D1C"), "switch": ("#BDBDBD", "#5E5E5E"),
        "link": ("#0B5CC4", "#7FB2F7"), "code": ("#8A6500", "#EDD080"),
        "added": ("#E6F4EC", "#1C3329"), "removed": ("#FBEAE8", "#3B2523"),
        "select": ("#CFE0FA", "#3F5875"),
        # Service colors for bars and rings, then the shades that stay readable as text.
        "nexus_text": ("#4555D6", "#B1B9F9"),
        "codex": ("#1E9B7B", "#1E9B7B"), "codex_text": ("#187B62", "#22AF8A"),
        "claude": ("#D97757", "#D97757"), "claude_text": ("#B54C29", "#DC8468"),
        "agy": ("#4C8DF5", "#8AB4F8"), "agy_text": ("#0E63ED", "#8AB4F8"),
    }
    SERVICES = ("codex", "claude", "agy")

    def set(self, dark):
        self.dark = dark
        for name, pair in self.PAIRS.items():
            setattr(self, name, pair[int(dark)])


C = Colors()
C.set(False)


def tone(color, default="sub"):
    """Resolve a palette name at paint time so artwork follows theme changes."""
    color = color or default
    return getattr(C, color) if color in C.PAIRS else color


def service_rules():
    return "".join(f"""
    QLabel[service="{name}"],QLabel#small[service="{name}"],QLabel#muted[service="{name}"],QLabel#accent[service="{name}"],QLabel#choiceSign[service="{name}"],
    QRadioButton#meetingLead[service="{name}"]:enabled {{color:{getattr(C, name + "_text")};}}
    QProgressBar#limit[service="{name}"]::chunk {{background:{getattr(C, name)};border-radius:2px;}}"""
                   for name in C.SERVICES)


def sheet():
    return service_rules() + f"""
    QWidget {{color:{C.text};font-size:14px;}}
    QMainWindow,QDialog,QFrame#page,QWidget#page {{background:{C.page};}}
    QLabel,QScrollArea,QScrollArea>QWidget>QWidget,QStackedWidget,QTextBrowser {{background:transparent;border:0;}}

    QFrame#card {{background:transparent;border-radius:12px;border:1px solid {C.line};}}
    QFrame#modelCard {{background:{C.panel};border:1px solid {C.line};border-radius:14px;}}
    QFrame#row {{background:transparent;border:0;border-bottom:1px solid {C.line};}}
    QFrame#composer {{background:transparent;border:0;border-bottom:1px solid {C.edge};}}
    QFrame#approvalCard {{background:{C.panel};border-radius:18px;border:1px solid {C.edge};}}
    QFrame#composer[active=true] {{border-color:{C.muted};}}
    QLabel#usageValue {{font-size:12px;font-weight:600;}}
    QPushButton#usageGroup {{padding:1px 2px;font-size:12px;color:{C.sub};border-radius:5px;}}
    QProgressBar#limitLow::chunk {{background:{C.bad};border-radius:2px;}}
    QFrame#bar {{background:{C.page};border:0;}}
    QFrame#nav,QWidget#nav {{background:{C.nav};border:0;}}
    QFrame#request {{background:{C.request};border-radius:5px;}}
    QFrame#soft {{background:{C.alt};border-radius:12px;}}
    QFrame#alert {{background:{C.warn_bg};border-radius:12px;}}
    QFrame#deletion {{background:{C.bad_bg};border-radius:12px;}}
    QFrame#usagePopup {{background:{C.page};border-radius:18px;border:1px solid {C.edge};}}
    QFrame#usageCard {{background:{C.panel if C.dark else C.nav};border:0;border-radius:12px;}}
    QFrame#hr,QFrame#navline,QFrame#vr {{background:{C.line};border:0;}}

    QLabel#brand {{font-size:16px;font-weight:600;}}
    QLabel#hero {{font-size:27px;font-weight:400;}}
    QLabel#title {{font-size:20px;font-weight:600;}}
    QLabel#head {{font-size:16px;font-weight:600;}}
    QLabel#strong,QTextBrowser#strong {{font-size:14px;font-weight:600;}}
    QLabel#medium,QTextBrowser#medium {{color:{C.sub};}}
    QLabel#body {{color:{C.muted};font-size:14px;}}
    QLabel#desc,QTextBrowser#desc {{font-size:13px;color:{C.muted};}}
    QLabel#muted,QTextBrowser#muted {{font-size:13px;color:{C.muted};}}
    QLabel[removed=true],QTextBrowser[removed=true] {{text-decoration:line-through;}}
    QLabel#small,QTextBrowser#small {{font-size:12px;color:{C.muted};}}
    QLabel#about {{font-size:12px;color:{C.muted};}}
    QLabel#accent {{font-size:13px;font-weight:600;}}
    QLabel#ok {{font-size:12px;color:{C.good};}}
    QLabel#bad {{color:{C.bad};font-size:13px;}}
    QLabel#alertText {{color:{C.warn};font-size:13px;}}
    QLabel#noticeText {{color:{C.sub};font-size:13px;}}
    QLabel#warning {{background:{C.warn_bg};color:{C.warn};font-size:13px;border-radius:10px;padding:10px 12px;}}
    QLabel#hint {{background:{C.alt};color:{C.sub};font-size:13px;border-radius:10px;padding:10px 12px;}}
    QLabel#tag {{background:{C.alt};color:{C.sub};font-size:12px;border-radius:7px;padding:3px 8px;}}
    QLabel#key {{background:{C.alt};color:{C.sub};font-size:12px;border-radius:6px;padding:3px 8px;}}
    QLabel#navLabel,QLabel#navMuted,QLabel#pinnedTitle {{font-size:12px;color:{C.muted};}}
    QLabel#navText,QLabel#groupTitle {{font-size:13px;}}
    QLabel#navWarn {{font-size:12px;color:{C.warn};}}
    QLabel#navBad {{font-size:12px;color:{C.bad};}}
    QFrame#runningDot {{background:{C.good};border:none;border-radius:4px;}}
    QFrame#waitingDot {{background:{C.waiting};border:none;border-radius:4px;}}
    QFrame#unreadDot {{background:{"#69ABFF" if C.dark else "#2574DB"};border:none;border-radius:4px;}}

    QCheckBox,QRadioButton {{background:transparent;spacing:8px;}}
    QRadioButton:disabled {{color:{C.muted};}}
    QRadioButton#meetingLead {{font-weight:600;min-height:32px;}}
    QRadioButton#meetingLead::indicator {{width:14px;height:14px;border:1px solid {C.focus};border-radius:8px;}}
    QRadioButton#meetingLead::indicator:checked {{width:6px;height:6px;border:5px solid {C.primary};background:{C.page};}}
    QRadioButton#meetingLead::indicator:disabled {{border-color:{C.muted};}}
    QTabBar#nexusTabs::tab {{color:{C.muted};padding:8px 18px;min-width:68px;height:22px;border-bottom:2px solid {C.line};}}
    QTabBar#nexusTabs::tab:hover {{background:{C.alt};color:{C.text};}}
    QTabBar#nexusTabs::tab:selected {{color:{C.text};font-weight:600;border-color:{C.primary};}}
    QPushButton {{background:transparent;color:{C.sub};border:1px solid transparent;padding:6px 10px;border-radius:9px;}}
    QPushButton:hover,QPushButton#soft:hover {{background:{C.alt};color:{C.text};}}
    QPushButton:pressed {{background:{C.pick};}}
    QPushButton#outline,QPushButton#primary,QPushButton#deny,QPushButton#danger {{padding:6px 14px;}}
    QPushButton#outline {{border:1px solid {C.edge};color:{C.text};}}
    QPushButton#primary,QPushButton#send {{background:{C.primary};color:{C.on_primary};font-weight:600;}}
    QPushButton#primary:hover,QPushButton#send:hover {{background:{C.hover};}}
    QPushButton#send {{border-radius:18px;padding:0;}}
    QPushButton#danger {{background:#C0352B;font-weight:600;color:white;}}
    QPushButton#danger:hover {{background:#A32A21;}}
    QPushButton#deny {{background:{C.bad_bg};color:{C.bad};font-weight:600;}}
    QPushButton#deny[keyboardFocus="true"]:focus {{border-color:{C.bad};}}
    QPushButton#deny:hover {{background:#C0352B;color:white;}}
    QPushButton#deny:pressed {{background:#A32A21;color:white;}}
    QPushButton#deny:disabled {{background:{C.alt};color:{C.muted};}}
    QPushButton#flat {{font-size:13px;padding:5px 8px;}}
    QPushButton#quiet {{font-size:12px;color:{C.muted};padding:4px 6px;}}
    QPushButton#active {{background:{C.pick};color:{C.text};font-size:13px;padding:5px 8px;}}
    QPushButton#folderRow {{border:1px solid {C.line};border-radius:12px;padding:0;}}
    QPushButton#folderRow:hover {{background:{C.alt};}}
    QPushButton#folderRow[keyboardFocus="true"]:focus {{border-color:{C.focus};}}
    QPushButton#step {{padding:0;border-radius:5px;}}
    QPushButton#step:hover {{background:{C.alt};}}
    QLabel#stepVerb,QLabel#stepTitle {{font-size:13px;color:{C.muted};}}
    QLabel#stepNow {{font-size:13px;color:{C.text};}}
    QLabel#stepHead,QLabel#stepWho {{font-size:13px;font-weight:600;}}
    QLabel#stepNote {{font-size:13px;color:{C.muted};}}
    QLabel#peek {{font-family:"Cascadia Mono","Consolas","Malgun Gothic";font-size:12px;color:{C.muted};}}
    QLabel#plus {{font-size:13px;color:{C.good};}}
    QLabel#minus {{font-size:13px;color:{C.bad};}}
    QTextEdit#code {{font-family:"Cascadia Mono","Consolas","Malgun Gothic";font-size:12px;background:{C.panel if C.dark else C.nav};color:{C.text};border:0;border-radius:10px;}}
    QPushButton#link {{color:{C.sub};padding:4px 8px;font-size:13px;}}
    QPushButton#icon,QPushButton#navIcon {{padding:0;}}
    QPushButton#project {{color:{C.text};font-size:14px;font-weight:600;padding:5px 7px;}}
    QPushButton#nav {{padding:0 9px;color:{C.text};text-align:left;font-size:14px;}}
    QPushButton#settingsItem {{padding:0 9px;text-align:left;color:{C.sub};font-size:14px;}}
    QPushButton#nav:hover,QPushButton#navIcon:hover,QPushButton#settingsItem:hover {{background:{C.pick};color:{C.text};}}
    QPushButton#settingsItem:checked {{background:{C.pick};color:{C.text};font-weight:600;}}
    QPushButton#command:checked {{background:{C.alt};}}
    QPushButton#command:hover {{background:{C.pick};}}
    QPushButton#command:disabled QLabel {{color:{C.muted};}}
    QLabel#choiceSign {{color:{C.muted};}}
    QLabel#choiceTick {{font-family:"Cascadia Mono","Consolas","Malgun Gothic";font-size:13px;color:{C.muted};}}
    QFrame#choice {{border-radius:9px;}}
    QFrame#choice[current="true"] {{background:{C.alt};}}
    QPushButton[keyboardFocus="true"]:focus,QPushButton#outline[keyboardFocus="true"]:focus {{border-color:{C.focus};}}
    QPushButton:disabled {{background:transparent;color:{C.muted};}}
    QPushButton#primary:disabled,QPushButton#send:disabled,QPushButton#danger:disabled {{background:{C.pick};color:{C.muted};}}
    QPushButton#outline:disabled {{color:{C.muted};border-color:{C.line};}}

    QLineEdit,QSpinBox,QComboBox {{background:{C.panel};color:{C.text};border:1px solid {C.edge};border-radius:9px;padding:5px 10px;}}
    QComboBox {{padding-right:28px;font-size:13px;}}
    QComboBox:hover {{background:{C.alt};}}
    QComboBox#compact {{padding:0;border:1px solid transparent;background:transparent;color:{C.sub};}}
    QComboBox#compact:hover,QComboBox#compact:on {{background:{C.alt};color:{C.text};}}
    QComboBox {{combobox-popup:0;}}
    QComboBoxPrivateContainer {{background:transparent;border:0;}}
    QComboBox::drop-down {{width:0;border:none;}}
    QSpinBox:focus,QLineEdit:focus,QComboBox[keyboardFocus="true"]:focus,
    QComboBox#compact[keyboardFocus="true"]:focus {{border-color:{C.focus};}}
    QSpinBox::up-button,QSpinBox::down-button {{width:26px;border:0;background:transparent;}}
    QSpinBox::up-arrow,QSpinBox::down-arrow {{image:none;width:0;height:0;}}
    QComboBox:disabled,QSpinBox:disabled {{color:{C.muted};border-color:{C.line};}}
    QComboBox#compact:disabled {{color:{C.muted};border-color:transparent;}}
    QComboBox QAbstractItemView {{border:1px solid {C.edge};border-radius:10px;background:{C.panel};
      selection-background-color:{C.pick};selection-color:{C.text};outline:none;padding:0;}}
    QComboBox QAbstractItemView::item {{min-height:30px;padding:0 8px;margin:2px 3px;border:0;border-radius:7px;}}
    QComboBox QAbstractItemView::item:selected {{background:{C.pick};color:{C.text};}}
    QLineEdit#finder {{background:transparent;border:1px solid transparent;padding:0 6px 0 6px;}}
    QLineEdit#finder:hover {{background:{C.pick};}}
    QLineEdit#finder:focus {{background:{C.panel};border-color:{C.focus};}}
    QPlainTextEdit {{background:transparent;border:none;color:{C.text};font-size:15px;}}
    QPlainTextEdit#logs {{background:{C.alt};border-radius:10px;color:{C.sub};font-size:12px;padding:7px;}}
    QTextEdit#request {{background:{C.alt};border:0;border-radius:10px;font-size:14px;padding:9px;}}

    QListWidget {{border:none;background:transparent;outline:none;}}
    QListWidget#recents::item {{padding:0;border:1px solid transparent;border-radius:9px;}}
    QListWidget#recents::item:hover,QListWidget#recents::item:selected {{background:{C.pick};}}
    QListWidget#recents[keyboardFocus="true"]:focus::item:selected {{border-color:{C.focus};}}
    QMenu {{background:{C.panel};border:1px solid {C.edge};border-radius:10px;padding:5px;}}
    QMenu#modelPicker {{menu-scrollable:1;}}
    QMenu::item {{padding:8px 24px 8px 12px;border-radius:7px;}}
    QMenu::item:selected {{background:{C.pick};}}
    QMenu::item:disabled {{color:{C.muted};background:transparent;}}
    QMenu::icon {{padding-left:9px;}}
    QMenu::separator {{height:1px;background:{C.line};margin:5px 7px;}}
    QScrollBar:vertical {{width:9px;background:transparent;margin:1px;}}
    QScrollBar::handle:vertical {{background:{C.edge};min-height:32px;border-radius:3px;}}
    QScrollBar::handle:vertical:hover {{background:{C.focus};}}
    QScrollBar:horizontal {{height:9px;background:transparent;margin:1px;}}
    QScrollBar::handle:horizontal {{background:{C.edge};min-width:32px;border-radius:3px;}}
    QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal {{width:0;}}
    QScrollBar::add-page:horizontal,QScrollBar::sub-page:horizontal {{background:transparent;}}
    QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {{height:0;}}
    QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {{background:transparent;}}
    QProgressBar {{background:{C.pick};border:none;border-radius:2px;}}
    QProgressBar::chunk {{background:{C.primary};border-radius:2px;}}
    """
