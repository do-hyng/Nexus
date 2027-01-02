"""A title belongs to the chat. An interrupted final message belongs to the answer."""
from nexus_desktop import room
from nexus_desktop.tests.test_finished_answers import Answers, Archive, MAINS


def message(text, phase="final_answer"):
    item = {"type": "agentMessage", "id": "one", "phase": phase}
    return [{"method": "item/started", "params": {"item": {**item, "text": ""}}},
            {"method": "item/agentMessage/delta", "params": {"itemId": "one", "delta": text}},
            {"method": "item/completed", "params": {"item": {**item, "text": text}}}]


class TitleAndFinal(Answers):
    def test_the_language_hint_only_goes_to_antigravity_on_its_first_request(self):
        for name in MAINS:
            with self.subTest(name=name):
                tag = "title" if name == "agy" else "nexus-title"
                self.state(**{name: {"text": f"<{tag}>Notes</{tag}>\nDone"}})
                w = self.begin()
                first = self.ask(name, "Write notes in English")
                self.assertEqual(first, "Write notes in English")
                rule = self.connections(name)[-1]["rules"]
                self.assertEqual(self.shown(f"<{tag}>"), 0)
                second = self.ask(name, "Continue")
                self.assertEqual(second, "Continue")
                self.assertIn(f"<{tag}>…</{tag}>", rule)
                self.assertEqual("in the user's language" in rule, name == "agy")
                w.close()

    def test_a_blank_html_title_in_a_later_answer_survives_reopening_and_switching(self):
        page = "<title> </title>\n<body>Coming soon</body>"
        for main in MAINS:
            with self.subTest(main=main):
                tag = "title" if main == "agy" else "nexus-title"
                self.state(**{main: {"text": f"<{tag}>Website</{tag}>\nReady.", "then": {"text": page}}})
                w = self.begin()
                self.ask(main, "Start a site")
                self.ask(main, "Give me an empty HTML title and a placeholder body.")
                live = w.activity.answers[-1]["text"]
                self.reopen()
                shown = self.shown("<title> </title>")
                prompt = self.ask(self.other(main))
                self.win.close()
                self.assertEqual(live, page)
                self.assertEqual(shown, 1)
                self.assertEqual(prompt.count(page), 1)

    def test_a_repeated_title_stays_out_of_later_drafts_updates_and_answers(self):
        for name in ("codex", "claude"):
            with self.subTest(name=name):
                update = "<nexus-title>New title</nexus-title>\nWorking on the page."
                page = "<title>Home</title>\n<body>Welcome</body>"
                self.state(**{name: {"text": "<nexus-title>First title</nexus-title>\nReady.",
                                     "then": {"partial": update, "wait_for_release": True, "update": update,
                                              "text": "<nexus-title>Last title</nexus-title>\n" + page}}})
                w = self.begin()
                self.ask(name, "Start a site")
                self.send("Write the page", provider=name)
                self.wait(lambda: w.chat.draft_panel)
                draft = w.chat.draft_panel.view.toPlainText()
                (self.bin / "release").touch()
                self.idle()
                (self.bin / "release").unlink()
                self.assertTrue(draft.startswith("Working on"), draft)
                self.assertEqual(w.chat.caption, "First title")
                self.assertEqual(w.activity.answers[-1]["text"], page)
                self.assertEqual([self.shown(t) for t in ("nexus-title", "Working on the page.", "Welcome")], [0, 1, 1])
                self.assertNotIn("nexus-title", str(Archive.read(w.session)[0]))
                self.reopen()
                prompt = self.ask(self.other(name))
                self.assertIn(page, prompt)
                self.assertNotIn("nexus-title", prompt)
                self.win.close()

    def test_final_item_before_disconnect_survives_restart_and_switch(self):
        for phase in ("final_answer", "commentary", None):
            with self.subTest(phase=phase):
                text = "<title>Migration</title>\nDo not repeat the migration."
                self.state(codex={"mode": "noend", "events": message(text, phase)})
                self.begin()
                self.send("Make the change", provider="codex")
                self.idle()
                self.assertEqual(self.recorded("Do not repeat"), 1)
                self.reopen()
                self.assertEqual(self.shown("Do not repeat"), 1)
                self.assertEqual(self.ask("claude").count("Do not repeat the migration."), 1)
                self.win.close()

    def test_codex_takes_a_correction_after_a_final_answer_in_the_same_turn(self):
        one, change, two = "First answer.", "Use blue instead.", "Updated answer."
        self.state(codex={"mode": "await_addition", "text": two, "events": message("<title>Color</title>\n" + one)})
        w = self.begin()
        self.send("Use red.", provider="codex")
        self.wait(lambda: w.accept and (w.chat.draft_panel or self.shown(one)))
        self.send(change)
        self.idle()
        self.assertEqual(len(self.turns("codex")), 1)
        self.assertEqual(self.additions(), [change])
        self.assertEqual([self.shown(t) for t in (one, change, two, "<title>")], [1, 1, 1, 0])
        self.state()
        w = self.reopen()
        self.assertEqual([self.shown(t) for t in (one, change, two)], [1, 1, 1])
        turn = Archive.read(w.session)[0][-1]
        self.assertEqual([t for _, t in room.messages(turn) if t in (one, change, two)], [one, change, two])
        prompt = self.ask("claude")
        self.assertEqual([prompt.count(t) for t in (one, change, two)], [1, 1, 1])
        self.assertLess(prompt.index(one), prompt.index(change))
        self.assertLess(prompt.index(change), prompt.index(two))

    def test_codex_continues_after_a_final_then_disconnects_before_retry(self):
        one, two = "Migration complete.", "Verification complete."
        events = message("<title>Migration</title>\n" + one)
        events.append({"method": "item/started", "params": {"item": {
            "type": "agentMessage", "id": "two", "phase": "final_answer", "text": ""}}})
        events.append({"method": "item/agentMessage/delta", "params": {"itemId": "two", "delta": "Verifying"}})
        self.state(codex={"mode": "noend", "events": events})
        self.begin(history=False)
        self.send("Migrate and verify", provider="codex")
        self.idle()
        self.state(codex={"text": two})
        w = self.reopen()
        self.assertTrue(w.session.retryable)
        w.chat.retry()
        self.wait(lambda: w.prompt is not None or w.state == "idle")
        if w.prompt:
            w.prompt.yes.click()
        self.idle()
        prompt = self.ask("agy")
        self.assertEqual([prompt.count(t) for t in (one, two, "Verifying")], [1, 1, 0], prompt)
        self.assertLess(prompt.index(one), prompt.index(two))
