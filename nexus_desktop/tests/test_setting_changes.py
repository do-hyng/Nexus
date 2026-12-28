"""Every setting is changed in one running chat. The AI goes on in its own conversation, uses the new setting and hears only the user."""
from nexus_desktop import settings
from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import team
from nexus_terminal.config import PROVIDERS

MODELS = {"codex": ("gpt-top", "gpt-mid"), "claude": ("claude-opus-9-9", "claude-sonnet-9-9"), "agy": ("gemini-9-pro", "claude-opus-9")}
TASK = {"role": "docs", "task": "Write the notes", "files": ["notes.md"]}


def pick(combo, value):
    combo.pick(value)
    combo.activated.emit(combo.currentIndex())


def option(turn, flag):
    args = turn["args"]
    return args[args.index(flag) + 1] if flag in args else None


class SettingChanges(DesktopFixture):
    def used(self, turn):
        """(model, effort, access) of a turn, as the client received them."""
        name = turn["name"]
        if name == "claude":
            access = {"plan": "read", "auto": "auto"}.get(option(turn, "--permission-mode"), "manual")
            return option(turn, "--model"), option(turn, "--effort"), access
        if name == "codex":
            made = self.connections(name)[-1]
            access = "read" if made["scope"] == "read-only" else "auto" if made["reviewer"] == "auto_review" else "manual"
            return turn["model"], turn["effort"], access
        denied = "write_file(*)" in turn["rules"]["deny"]
        return turn["model"], turn["effort"], "read" if denied else self.win.session.access.mode(self.win.cfg, self.win.session.cwd)

    def step(self, name, change=None, *, helper=None, **expected):
        """``helper``: (service, model, effort) that has to take the part, or False for none."""
        w, self.number = self.win, self.number + 1
        with self.subTest(self.number, main=self.main, change=name):
            if change:
                w.open_settings(settings.AGENTS)
                change(w.settings)
                self.idle()
                w.close_settings()
                self.wait(lambda: not w.fetching)
            self.state(**({p: {"handoffs": [TASK]} for p in PROVIDERS} if helper is not None else {}))
            if helper is not None:
                w.session.pool.close()  # the imitated clients hand over in the first request of a process
            start, text = len(self.turns()), f"Message {self.number}"
            self.send(text)
            self.idle()
            turns = self.turns()[start:]
            mine = [t for t in turns if t["name"] == self.main and t["prompt"].partition("\n\n[Nexus]")[0] == text]
            self.assertEqual(len(mine), 1, [t["prompt"] for t in turns] or w.notice_label.text())
            turn, = mine
            self.sid = self.sid or turn["sid"]
            self.assertEqual(turn["sid"], self.sid)
            self.expected.update(expected)
            for key, value in zip(("model", "effort", "access"), self.used(turn)):
                if self.expected.get(key):
                    self.assertEqual(value, self.expected[key], key)
            others = [t for t in turns if t is not turn]
            if helper:
                other, = others
                self.assertIn("Write the notes", other["prompt"])
                service, model, effort = helper
                self.assertEqual(other["name"], service)
                if model:
                    self.assertEqual(option(other, "--model") or other.get("model"), model)
                if effort:
                    self.assertEqual(option(other, "--effort") or other.get("effort"), effort)
            else:
                self.assertFalse(others)
            return turn

    def rules(self):
        return self.heard(self.main)

    def check(self, main):
        w = self.launch(*PROVIDERS)
        self.main, self.number, self.sid, self.expected = main, 0, None, {}
        w.save(lambda d: (team.set_main(d, provider=main, model=None, effort=None),
                          team.set_helper(d, "docs", provider=None, model=None, effort=None, policy="auto")))
        one, two = [p for p in PROVIDERS if p != main]

        def helper(role="docs", **value):
            return lambda s: s.change_helper(role, **value)

        def chosen(**value):
            return lambda s: s.change_main({"provider": main, "model": None, "effort": None, **value})

        first = self.step("nothing", access="auto")
        for service in (one, two):
            self.step("helper service", helper(provider=service, model=None, effort=None), helper=(service, None, None))
            self.step("helper model", helper(provider=service, model=MODELS[service][1], effort=None),
                      helper=(service, MODELS[service][1], None))
            self.step("helper effort", helper(provider=service, model=MODELS[service][0], effort="high"),
                      helper=(service, MODELS[service][0], "high"))
        self.step("always", helper(policy="always"), helper=(two, MODELS[two][0], "high"))
        self.assertIn("helper: docs", self.rules())
        self.step("other helper off", helper("review", policy="off"), helper=(two, MODELS[two][0], "high"))
        self.step("helper off", helper(policy="off"), helper=False)
        self.assertNotIn("helper: docs", self.rules())
        self.step("all helpers off", lambda s: [s.change_helper(r, policy="off") for r in team.HELPERS])
        self.step("all helpers on", lambda s: [s.change_helper(r, provider=one, model=None, effort=None, policy="auto")
                                              for r in team.HELPERS], helper=(one, None, None))
        self.step("one at a time", lambda s: s.change_parallel(False), helper=(one, None, None))
        self.step("side by side", lambda s: s.change_parallel(True), helper=(one, None, None))
        self.step("helper's service off", lambda s: s.switch(one, False), helper=False)
        self.step("helper's service on", lambda s: s.switch(one, True), helper=(one, None, None))

        self.step("main model", chosen(model=MODELS[main][1]), model=MODELS[main][1])
        self.step("main effort", chosen(model=MODELS[main][0], effort="high"), model=MODELS[main][0], effort="high")
        self.step("default permission", lambda s: pick(s.tool_mode, "read"), access="read")
        self.step("default permission again", lambda s: pick(s.tool_mode, "auto"), access="auto")
        before = self.step("nothing")
        for name, key, value in (("time limit", "timeout", 25), ("language", "language", "en"), ("theme", "theme", "dark"),
                                 ("send key", "send_key", "ctrl"), ("text size", "font_size", 17), ("activity", "show_activity", True)):
            turn = self.step(name, lambda s, k=key, v=value: s.setting(k, v))
            self.assertEqual(turn["pid"], before["pid"], name)  # the client keeps running, and so does its cache
        self.step("history off", lambda s: s.setting("history", False))
        self.step("history on", lambda s: s.setting("history", True))
        self.step("instructions", lambda s: s.setting("instructions", "Use orange."))
        self.assertIn("Use orange.", self.rules())
        self.step("no instructions", lambda s: s.setting("instructions", ""))
        self.assertNotIn("Use orange.", self.rules())

        # What is picked under the input belongs to this chat and comes before the settings.
        self.step("chat model", lambda s: w.composer.provider.select_choice((main, MODELS[main][1])), model=MODELS[main][1], effort=None)
        self.step("chat effort", lambda s: pick(w.composer.effort, "high"), effort="high")
        self.step("chat permission", lambda s: pick(w.composer.access, "read"), access="read")
        self.step("settings beside it", chosen(model=MODELS[main][0]))
        self.step("allowed models", lambda s: w.save(lambda d: d["providers"][main].update(allowed_models=[MODELS[main][1]])))
        self.assertEqual(self.connections(main)[0]["sid"], first["sid"])

        # Another AI takes one turn. Afterwards this one hears of that turn, and of nothing else.
        self.send("Aside", provider=one)
        self.idle()
        self.assertEqual(self.turns()[-1]["name"], one)
        self.send("Back", provider=main, model=MODELS[main][1])
        self.idle()
        self.assertEqual(self.turns()[-1]["name"], main, w.notice_label.text())
        back = self.turns(main)[-1]
        self.assertEqual(back["sid"], self.sid)
        self.assertIn("User: Aside", back["prompt"])
        self.assertNotIn("Message ", back["prompt"])

    def test_codex(self):
        self.check("codex")

    def test_claude(self):
        self.check("claude")

    def test_antigravity(self):
        self.check("agy")
