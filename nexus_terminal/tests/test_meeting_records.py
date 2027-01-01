"""Pending meetings can resume only from a coherent set of public contributions."""
import unittest

from nexus_terminal import planner, sessions
from nexus_terminal.config import ConfigError, PROVIDERS


def checkpoint():
    members = {p: {"provider": p, "model": p + "-model", "effort": "high"} for p in PROVIDERS}
    stage = planner.Stage(planner.CHAT, "chat", **members["claude"], web=True)
    meeting = {"lead": "claude", "members": members}
    plan = planner.Plan("Question", "question", "normal", "auto", [stage], meeting=meeting)
    return {"v": 1, "history": [], "links": {}, "accounts": {}, "rounds": 1, "options": {"model": "meeting"},
            "job": {"plan": plan.to_dict(), "index": 0, "results": []}}


class MeetingRecords(unittest.TestCase):
    def test_restore_before_and_during_each_phase(self):
        data = checkpoint()
        meeting = data["job"]["plan"]["meeting"]
        self.assertEqual(sessions.unpack(data)[0].meeting, meeting)
        rounds = {}
        meeting.update(topic=sessions.digest("topic"), rounds=rounds)
        for phase in ("proposal", "review", "response"):
            rows = rounds[phase] = {}
            for name in ("agy", "codex", "claude"):
                self.assertEqual(sessions.unpack(data)[0].meeting, meeting)
                rows[name] = f"{phase} from {name}"
        self.assertEqual(sessions.unpack(data)[0].meeting, meeting)

    def test_missing_meeting_or_mismatched_member_cannot_become_an_ordinary_retry(self):
        for mutate in (
            lambda d, m: d["options"].clear(),
            lambda d, m: d["job"]["plan"].pop("meeting"),
            lambda d, m: m.clear(),
            lambda d, m: m.update(lead="codex"),
            lambda d, m: m["members"].pop("agy"),
            lambda d, m: m["members"]["claude"].update(effort="low"),
            lambda d, m: m["members"]["agy"].update(provider="codex"),
            lambda d, m: m["members"]["codex"].update(write=True),
            lambda d, m: m["members"]["agy"].update(model=[]),
            lambda d, m: m["members"]["codex"].pop("effort"),
        ):
            data = checkpoint()
            mutate(data, data["job"]["plan"]["meeting"])
            with self.subTest(data=data), self.assertRaises(ConfigError):
                sessions.unpack(data)

    def test_a_placeholder_cannot_skip_a_speaker_or_a_phase(self):
        data = checkpoint()
        meeting = data["job"]["plan"]["meeting"]
        for rounds in ([], {"proposal": None}, {"proposal": {"codex": "  "}},
                       {"proposal": {"extra": "answer"}}, {"proposal": {"agy": {}}},
                       {"proposal": {"agy": "one"}, "review": {"claude": "reply"}},
                       {"response": {}}, {"final": {"codex": "done"}}):
            meeting.update(topic=sessions.digest("topic"), rounds=rounds)
            with self.subTest(rounds=rounds), self.assertRaises(ConfigError):
                sessions.unpack(data)
        meeting.update(topic="unknown", rounds={})
        with self.assertRaises(ConfigError):
            sessions.unpack(data)
