"""A continuing helper only skips acknowledged parts of the same public message."""
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nexus_desktop import handover, helpers


def memory():
    return helpers.Memory("code", "role-key", {}, "auto", "", None)


def excerpt(n, prior, live, earlier=None):
    current = memory()
    def shorten(data, *args):
        return current.update(data, earlier, (), *args)
    _, text = handover.snapshot("", prior, live, shorten, role="code", number=n)
    return current, json.loads(text.strip().splitlines()[-1])


class HelperDelta(TestCase):
    def test_public_request_is_seen_once_while_later_facts_and_intentional_repetitions_survive(self):
        text = "Confirm the price " * 60
        first = {"request": text}
        seen, data = excerpt(1, {}, first)
        self.assertEqual(data["current_user"], [text])
        first.update(events=[(0, "", "Use EUR")], answers=[{"text": "Confirmed 42."}])
        second = {"request": text}
        seen, data = excerpt(2, {1: first}, second, seen)
        self.assertEqual(data["previous"], [{"turn": 1, "later_user": "Use EUR", "answer": "Confirmed 42."}])
        self.assertEqual(data["current_user"], [text])
        first["answers"][0]["text"] = "Correction, 43."
        first["stopped"] = True
        second["events"] = [(0, "", "Use EUR")]
        seen, data = excerpt(3, {1: first, 2: second}, {"request": "Next"}, seen)
        self.assertEqual(data["previous"], [{"turn": 1, "answer": "Correction, 43.", "stopped": True},
                                            {"turn": 2, "later_user": "Use EUR"}])
        self.assertNotIn("Confirm the price", repr(seen))

    def test_absent_or_clipped_receipts_do_not_hide_unseen_messages(self):
        first = {"request": "first " + "x" * 2500}
        seen, _ = excerpt(1, {}, first)
        second = {"request": "next"}
        _, data = excerpt(2, {1: first}, second, seen)
        self.assertIn("first ", data["previous"][0]["user"])
        seen, _ = excerpt(1, {}, second)
        _, data = excerpt(3, {2: second}, {"request": "repeat"}, seen)
        self.assertEqual(data["previous"][0]["user"], "next")
        _, data = excerpt(2, {1: second}, {"request": "repeat"})
        self.assertEqual(data["previous"][0]["user"], "next")

    def test_identical_correction_at_a_new_position_is_new(self):
        first = {"request": "First", "events": [(0, "", "Again")]}
        seen, _ = excerpt(1, {}, first)
        second = {"request": "Next"}
        _, data = excerpt(2, {1: first}, second, seen)
        self.assertEqual(data["previous"], [])
        first["events"].append((0, "", "Again"))
        _, data = excerpt(2, {1: first}, second, seen)
        self.assertEqual(data["previous"], [{"turn": 1, "later_user": "Again"}])

    def test_compaction_before_dispatch_restores_full_rules_and_keeps_file_warning(self):
        worker = SimpleNamespace(identity="verified", login="one", context_epoch=0)
        pool = SimpleNamespace(hot={"claude": worker}, link_key=lambda _: "role-key")
        first = {"request": "Old task"}
        previous, _ = excerpt(1, {}, first)
        seat = SimpleNamespace(memory=previous, pool=pool, journal=SimpleNamespace())
        stage = SimpleNamespace(provider="claude", kind="code")
        def context(shorten):
            return handover.snapshot("Keep original wording.", {1: first}, {"request": "Continue"},
                                     shorten, role="code", number=2)
        with (patch.object(helpers.changes, "capture", return_value=object()),
              patch.object(helpers.changes, "since", return_value=("updated.md",))):
            current, get = helpers.prepare(seat, stage, "", "auto", {}, "", context, "Full duty", continued="Brief duty")
        self.assertIn("Brief duty", get())
        self.assertNotIn("Old task", get())
        worker.context_epoch += 1
        text = get()
        for word in ("Keep original wording.", "Old task", "Full duty", "updated.md"):
            self.assertIn(word, text)
        self.assertEqual(current.epoch, 1)
        pool.hot["claude"] = SimpleNamespace(context_epoch=0)
        self.assertIn("Full duty", get())
        self.assertNotIn("Brief duty", get())
        pool.hot.clear()  # forced close during dispatch
        self.assertIn("Full duty", get())

    def test_a_later_part_of_one_request_hears_a_correction_and_reports_but_no_known_turn(self):
        prior = {1: {"request": "Old task", "answers": [{"text": "Old answer"}]}}
        live = {"request": "Do both parts"}
        seen, data = excerpt(2, prior, live)
        self.assertEqual([row["turn"] for row in data["previous"]], [1])
        self.assertNotIn("completed_helpers", data)
        live.update(events=[(0, "", "Use EUR")], reports=[{"provider": "claude", "text": "Part one is done."}])
        _, data = excerpt(2, prior, live, seen)
        self.assertEqual(data, {"previous": [], "current_user": ["Do both parts", "Use EUR"],
                                "completed_helpers": [{"provider": "claude", "report": "Part one is done."}]})

    def prepared(self, seat, paths=(), **more):
        def context(shorten):
            return handover.snapshot("Keep original wording.", {1: {"request": "Old task"}}, {"request": "Continue"},
                                     shorten, role="code", number=2)
        with (patch.object(helpers.changes, "capture", return_value=object()),
              patch.object(helpers.changes, "since", return_value=paths)):
            return helpers.prepare(seat, SimpleNamespace(provider="claude", kind="code"), "", "auto", {}, "", context, "Full duty",
                                   continued="Brief duty", **more)

    def test_doubt_ends_the_conversation_only_of_a_client_from_an_earlier_request(self):
        for returning in (True, False):
            for paths in ((), None):
                with self.subTest(returning=returning, paths=paths):
                    worker = SimpleNamespace(identity="verified", login="one", context_epoch=0)
                    pool = Mock(hot={"claude": worker})
                    pool.link_key.return_value = "role-key"
                    seat = SimpleNamespace(memory=memory(), pool=pool, journal=SimpleNamespace(links={"role-key": {}}, borrowed=None))
                    _, get = self.prepared(seat, paths, returning=returning)
                    ended = returning and paths is None
                    self.assertEqual((pool.close.called, seat.journal.links), (ended, {} if ended else {"role-key": {}}))
                    # Without this mark a replaced client may resume its conversation, as it could within one request before.
                    self.assertIs(seat.journal.borrowed, worker if returning and not ended else None)
                    self.assertEqual("Brief duty" in get(), paths is not None)
                    self.assertEqual("Keep original wording." in get(), paths is None)

    def test_a_replaced_client_counts_its_own_compactions(self):
        """The first client shortened its conversation once and died. The next one did so as well, during this part."""
        pool = SimpleNamespace(hot={"claude": SimpleNamespace(context_epoch=1)}, link_key=lambda _: "role-key")
        seat = SimpleNamespace(memory=None, pool=pool, journal=SimpleNamespace(borrowed=None))
        current, get = self.prepared(seat, returning=False)
        pool.hot["claude"] = client = SimpleNamespace(identity="verified", login="one", context_epoch=0)
        self.assertIn("Full duty", get())
        seat.memory, client.context_epoch = current, 1
        _, get = self.prepared(seat, returning=False)
        for word in ("Keep original wording.", "Full duty"):
            self.assertIn(word, get())
