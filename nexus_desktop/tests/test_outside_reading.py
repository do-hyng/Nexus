"""Files outside the chat's folder. A main AI, a helper and a member of Assemble follow the same rule for reading."""
from unittest.mock import patch

from nexus_desktop import modes
from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import agy_acp, team
from nexus_terminal.config import PROVIDERS

NOTE = "D:/elsewhere/note.txt"
ACCESS = ("auto", "read", "manual", "full")


class OutsideReading(DesktopFixture):
    def setUp(self):
        super().setUp()
        allowed = patch.object(modes, "BLOCKED_DIRS", set())  # the temporary project may be below AppData
        allowed.start()
        self.addCleanup(allowed.stop)

    def start(self, mode, *names):
        w = self.launch(*names)
        w.session.access.select(mode, w.session.cwd, confirmed=mode == "full")
        w.refresh_access()
        return w

    def answer(self, allow=True):
        """Work on until the chat is idle and answer every request. Returns what was asked."""
        asked = []

        def done():
            card = self.win.prompt
            if isinstance(card, ToolPrompt) and card not in asked:
                asked.append(card)
                (card.yes if allow else card.no).click()
            return self.win.state == "idle"
        self.wait(done, 60)
        self.idle()
        return len(asked)

    def reads(self):
        return [(c["reading"], c["asked"]) for c in self.calls("claude") if "reading" in c]

    def test_helpers_of_claude_read_like_a_main_ai(self):
        for mode in ACCESS:
            for role in team.READ_ONLY:
                with self.subTest(mode=mode, role=role):
                    self.state(codex={"handoffs": [{"role": role, "task": "Look at the note", "files": [], "service": "claude"}]},
                               claude={"outside": NOTE, "text": "read it"})
                    before = len(self.reads())
                    w = self.start(mode, "codex", "claude")
                    w.save(lambda d: team.set_helper(d, role, provider="claude", model=None, effort=None, policy="auto"))
                    self.send("Check the note", provider="codex")
                    asked = self.answer()
                    self.assertEqual(self.reads()[before:], [("allow", mode == "manual")])
                    self.assertEqual(asked, int(mode == "manual"))
                    rows = [d for _, kind, d in Archive.read(w.session)[0][-1]["events"] if kind == "helper"]
                    self.assertEqual([(d["provider"], d["state"]) for d in rows], [("claude", "done")])
                    w.close()

    def test_every_member_of_assemble_reads_in_every_round(self):
        for mode, lead in zip(ACCESS, (*PROVIDERS, "codex")):
            with self.subTest(mode=mode, lead=lead):
                self.state(**{p: {"text": f"idea-{p}\nREPLY: none"} for p in PROVIDERS if p != "claude"},
                           claude={"outside": NOTE, "text": "idea\nREPLY: none"})
                before = len(self.reads())
                w = self.start(mode, *PROVIDERS)
                w.save(lambda d, lead=lead: team.set_meeting(d, lead=lead))
                w.composer.provider.select_choice(team.MEETING)
                self.send("Review the other folder")
                asked = self.answer()
                reads = self.reads()[before:]
                self.assertEqual({r[0] for r in reads}, {"allow"})
                self.assertEqual({r[1] for r in reads}, {mode == "manual"})
                self.assertGreaterEqual(len(reads), 2)  # its proposal and its review
                self.assertEqual(asked, len(reads) if mode == "manual" else 0)
                rows = [d for _, kind, d in Archive.read(w.session)[0][-1]["events"] if kind == "helper"]
                self.assertEqual({d["state"] for d in rows}, {"done"})
                w.close()

    def test_a_declined_member_goes_on_and_the_others_too(self):
        self.state(**{p: {"text": "idea\nREPLY: none"} for p in PROVIDERS if p != "claude"},
                   claude={"outside": NOTE, "text": "could not read it\nREPLY: none"})
        w = self.start("manual", *PROVIDERS)
        w.save(lambda d: team.set_meeting(d, lead="codex"))
        w.composer.provider.select_choice(team.MEETING)
        self.send("Review the other folder")
        self.assertEqual(self.answer(allow=False), 2)
        self.assertEqual(self.reads(), [("deny", True)] * 2)
        states = [(d["provider"], d["state"]) for _, kind, d in Archive.read(w.session)[0][-1]["events"] if kind == "helper"]
        self.assertEqual(sorted(set(states)), [("agy", "done"), ("claude", "limited"), ("codex", "done")])
        self.assertEqual(w.activity.answers[-1]["provider"], "codex")

    def test_antigravity_in_a_read_only_chat_answers_instead_of_ending(self):
        for path, allowed in ((NOTE, True), ("D:/elsewhere/.env", False), ("D:/elsewhere/.git/config", False), ("D:/elsewhere/.env.example", True)):
            for history in (True, False):
                with self.subTest(path=path, history=history):
                    self.state(agy={"outside": path, "text": "The word is blue"})
                    w = self.start("read", "agy")
                    w.save(lambda d, history=history: edit_preferences(d, history=history))
                    before = len([c for c in self.calls("agy") if "permission" in c])
                    self.send("What does the note say?", provider="agy")
                    self.assertEqual(self.answer(), 0)
                    self.assertEqual([c["permission"] for c in self.calls("agy") if "permission" in c][before:], ["ok" if allowed else "no"])
                    said = w.activity.answers[-1]["text"]
                    self.assertEqual("The word is blue" in said, allowed)
                    self.assertEqual(agy_acp.BLOCKED_SHOWN in said, not allowed)
                    w.close()

    def test_antigravity_still_asks_in_manual_mode(self):
        self.state(agy={"outside": NOTE, "text": "The word is blue"})
        self.start("manual", "agy")
        self.send("What does the note say?", provider="agy")
        self.assertEqual(self.answer(), 1)
