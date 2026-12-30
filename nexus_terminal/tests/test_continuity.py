"""Reproducible offline checks for durable state, handoffs, accounting and ownership."""
from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

from nexus_terminal import app, planner, providers, sessions, workers
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal, seal, unseal
from nexus_terminal.tests import test_nexus_terminal as baseline
from nexus_terminal.transport import Interrupted
from nexus_terminal.workers import key_for

alive = baseline.EndToEndTests.alive
USAGE = baseline.USAGE


def job(text, provider="codex", write=False):
    return planner.Plan(text, "question", "normal", "auto", [planner.Stage(planner.CHAT, "chat", provider, None, None, write, True)])


class Continuity(baseline.Base):
    def journal(self, path=None):
        with mock.patch.dict(os.environ, self.env):
            return Journal(self.config, str(path or self.project))

    def new_process(self, *args):
        proc = subprocess.Popen([sys.executable, "-B", "-m", baseline.DRIVER, "--config", str(self.config),
                                 *args], cwd=self.project, env=self.env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def cleanup():
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=10)
        self.addCleanup(cleanup)
        return proc

    def wait_turn(self, name, num=1):
        start = time.monotonic()
        while time.monotonic() - start < 16:
            rows = self.turns(name)
            if len(rows) >= num:
                return rows[num - 1]
            time.sleep(0.04)
        self.fail(f"no turn {name} {num}")

    def test_hot_reuse_cold_resume_and_reset_all_providers(self):
        for name in ("codex", "claude", "agy"):
            with self.subTest(name=name):
                self.cli("enable", name)
                rc, out, err = self.cli("run", "첫질문", "그다음질문")
                self.assertEqual(rc, app.OK, err)
                first, second = self.turns(name)
                self.assertEqual((first["sid"], first["pid"]), (second["sid"], second["pid"]))
                self.assertNotIn("첫질문", second["prompt"])
                self.assertFalse(alive(second["pid"]))
                self.assertEqual(out.count("'percent': 75.0"), 2)
                self.assertEqual(self.journal().sessions()[0]["state"], "done")
                before = len(self.calls())
                self.assertEqual(self.cli("resume")[0], app.OK)
                self.assertEqual(len(self.calls()), before)
                self.assertEqual(self.cli("run", "계속질문", "--session", "last")[0], app.OK)
                third = self.turns(name)[2]
                self.assertEqual(first["sid"], third["sid"])
                self.assertNotEqual(first["pid"], third["pid"])
                self.assertNotIn("첫질문", third["prompt"])
                self.assertEqual(self.cli("run", "새질문")[0], app.OK)
                self.assertNotEqual(self.turns(name)[3]["sid"], first["sid"])
                self.cli("disable", name)

    def test_two_additions_join_the_live_turn_once(self):
        for name in ("claude", "codex", "agy"):
            with self.subTest(name=name):
                # Do not carry enabled providers or session history into the next subtest.
                self.config = self.tmp / name / "config.json"
                self.assertEqual(self.cli("enable", name)[0], 0)
                behavior = {"delay": 0.25} if name == "agy" else {"mode": "await_addition"}
                self.state(**{name: behavior})
                code, out, err = self.cli("run", "첫 질문", "--add", "첫 변경", "--add", "둘째 변경")
                self.assertEqual(code, 0, err)
                rows = self.calls(name)
                changes = [r["addition"] for r in rows if "addition" in r]
                if name == "agy":
                    self.assertEqual(len(self.turns(name)), 2, out)
                    changes = [self.turns(name)[-1]["prompt"]]
                else:
                    self.assertEqual(len(self.turns(name)), 1, out)
                self.assertEqual(len(changes), 1, out)
                self.assertIn("첫 변경", changes[0])
                self.assertIn("둘째 변경", changes[0])
                j = self.journal()
                history, pending, _ = j.load()
                self.assertIsNone(pending)
                self.assertEqual(history[-1][0].count("첫 변경"), 1)
                self.assertEqual(history[-1][0].count("둘째 변경"), 1)

    def test_two_separate_external_additions_and_no_second_owner(self):
        self.cli("enable", "claude")
        self.state(claude={"mode": "await_addition", "additions": 2})  # however long a busy machine takes to start each program
        proc = self.new_process("run", "기본 작업")
        turn = self.wait_turn("claude")
        j = self.journal()
        target = j.sessions()[0]["id"]
        self.assertEqual(self.cli("add", "추가 메시지 A", "--session", target)[0], app.OK)
        self.assertEqual(self.cli("resume", target)[0], USAGE)
        self.assertEqual(self.cli("add", "추가 메시지 B")[0], app.OK)
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, app.OK, (out + err).decode())
        joins = [r for r in self.calls("claude") if "addition" in r]
        self.assertEqual(len(joins), 2)
        self.assertEqual({r["pid"] for r in joins}, {turn["pid"]})
        self.assertIn("메시지 A", joins[0]["addition"])
        self.assertIn("메시지 B", joins[1]["addition"])
        self.assertEqual(self.cli("add", "늦은 입력")[0], USAGE)

    def test_cold_resume_and_retry(self):
        self.cli("enable", "claude")
        self.state(claude={"mode": "quota"})
        self.assertEqual(self.cli("run", "로그인 기능 구현해줘")[0], app.FAILED)
        j = self.journal()
        _, pending, _ = j.load()
        self.assertEqual((j.state, pending[1:]), ("paused", (0, [])))
        self.state()
        rc, _, err = self.cli("retry")
        self.assertEqual(rc, app.OK, err)
        self.assertEqual([c["name"] for c in self.turns()], ["claude", "claude"])
        self.assertEqual(self.cli("retry")[0], USAGE)
        self.assertEqual(j.sessions()[0]["state"], "done")

    def test_crash_unknown_and_explicit_retry(self):
        self.cli("enable", "claude")
        self.state(claude={"mode": "hang"})
        proc = self.new_process("run", "로그인 기능 구현해줘", "--write")
        turn = self.wait_turn("claude")
        proc.kill()
        proc.communicate(timeout=10)
        if os.name == "nt":
            end = time.monotonic() + 4
            while alive(turn["pid"]) and time.monotonic() < end:
                time.sleep(0.05)
            self.assertFalse(alive(turn["pid"]))
        else:
            import signal
            os.killpg(turn["pid"], signal.SIGKILL)
        j = self.journal()
        self.assertEqual(j.sessions()[0]["state"], "uncertain")
        self.state()
        self.assertEqual(self.cli("resume")[0], 0)
        self.assertEqual(self.cli("retry")[0], app.DECLINED)
        self.assertEqual(self.cli("add", "몰래 보내지 않음")[0], USAGE)
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(self.cli("retry", "--confirm-unknown")[0], 0)
        self.assertEqual(len(self.turns()), 2)

    def test_a_writer_and_a_reader_are_isolated(self):
        self.cli("enable", "codex")
        self.assertEqual(self.cli("run", "로그인 기능 구현해줘", "--write")[0], app.OK)
        self.assertEqual(self.cli("run", "설명해줘", "--session", "last")[0], app.OK)
        a, b = self.turns()
        self.assertNotEqual(a["sid"], b["sid"])
        self.assertEqual([r["scope"] for r in self.calls() if "scope" in r], ["workspace-write", "read-only"])

    def test_changed_account_resumes_but_a_foreign_conversation_is_refused(self):
        for name in ("codex", "claude", "agy"):
            with self.subTest(name=name):
                self.cli("enable", name)
                self.state()
                self.assertEqual(self.cli("run", "일반 질문")[0], 0)
                self.state(**{name: {"user": "different"}})
                rc, _, err = self.cli("run", "이어가기", "--session", "last")
                self.assertEqual(rc, app.OK, err)
                first, second = self.turns(name)
                self.assertEqual(first["sid"], second["sid"])
                self.state(**{name: {"mode": "badid", "user": "different"}})
                rc, _, err = self.cli("run", "다음 질문", "--session", "last")
                self.assertEqual(rc, app.FAILED)
                self.assertIn("다른 대화", err)
                self.cli("disable", name)

    def test_a_claude_helper_with_more_rights_than_given_is_stopped(self):
        for write, chosen, wider in ((True, "acceptEdits", ("auto", "bypassPermissions", "unheard-of")), (False, "manual", ("acceptEdits",))):
            worker = workers.Worker.__new__(workers.Worker)
            worker.full, worker.claude_mode = False, chosen
            for mode in (chosen, "default", "plan", None):
                worker.observed({"permissionMode": mode})
            for mode in wider:
                with self.subTest(chosen=chosen, mode=mode), self.assertRaises(Interrupted):
                    worker.observed({"permissionMode": mode})

    def test_mismatched_claude_result_and_bad_sandbox_fail_closed(self):
        self.cli("enable", "claude", "codex")
        self.state(claude={"mode": "mismatch"}, codex={"mode": "network"})
        self.assertEqual(self.cli("run", "질문", "--provider", "claude")[0], app.FAILED)
        self.assertEqual(self.cli("run", "질문", "--provider", "codex")[0], app.FAILED)
        self.assertFalse(self.turns("codex"))

    def test_cache_counters_new_total_and_coverage(self):
        for n, usage in (("codex", dict(input=120, cached=90)), ("claude", dict(input=10, cached=90, write=20)),
                         ("agy", dict(input=30, cached=90))):
            self.assertEqual(providers.cache_stats(n, usage), dict(total=120, cached=90, fresh=30, percent=75.0))
        self.assertIsNone(providers.cache_stats("codex", dict(input=9, cached=10)))
        self.assertIsNone(providers.cache_stats("claude", dict(input=20, cached=12)))
        self.assertIsNone(providers.cache_stats("agy", dict(input=10)))

    def test_project_scope_stale_revision_and_protection(self):
        j = self.journal()
        with j.own():
            j.save("done", [("test-nexus-secret", "answer")], None, {})
        with self.assertRaises(ConfigError):
            self.journal(self.tmp).load(j.sid)
        j2 = self.journal()
        j2.load(j.sid)
        with j.own():
            j.save("done", [], None, {})
        with self.assertRaises(ConfigError), j2.own():
            self.fail("A stale owner obtained the lease")
        if os.name == "nt":
            self.assertNotIn(b"test-nexus-secret", j.db.read_bytes())
        self.assertEqual(unseal(seal({"ok": 1})), {"ok": 1})
        with self.assertRaises(ConfigError):
            unseal(b"?bad")

    @unittest.skipUnless(os.name == "nt", "Windows user key")
    def test_damage_is_told_apart_from_a_key_that_is_unavailable(self):
        value = {"model": ["codex", "gpt-top"], "room": {"enabled": True, "note": "한글 지침"}}
        blob, real = seal(value), sessions._dpapi
        for n in range(1, len(blob)):
            for damaged in (blob[:n], blob[:n] + bytes([blob[n] ^ 0x41]) + blob[n + 1:]):
                # The error codes differ from byte to byte. Windows even ignores some of them.
                with contextlib.suppress(sessions.InvalidRecord):
                    self.assertEqual(unseal(damaged), value)

        def failing(times):
            left = iter(range(times))

            def call(data, encrypt):
                if next(left, None) is not None:
                    raise ConfigError("key unavailable")
                return real(data, encrypt)

            return mock.patch.object(sessions, "_dpapi", call)

        for record in (blob, blob[:99]):  # nothing is damaged for good as long as the key itself is in doubt
            with self.assertRaises(ConfigError) as caught, failing(2):
                unseal(record)
            self.assertNotIsInstance(caught.exception, sessions.InvalidRecord)
        with failing(1):  # the key came back in between
            self.assertEqual(unseal(blob), value)

    def test_unread_addition_recovered_once(self):
        j = self.journal()
        plan = job("첫 질문")
        with j.own():
            j.save("running", [], (plan, 0, []), {}, route="답변")
            j.enqueue("놓치지 않기")
        n = self.journal()
        history, pending, options = n.load()
        self.assertEqual(n.state, "uncertain")
        self.assertIn("놓치지 않기", pending[0].request)
        # The client never saw it, so it must also go out when the turn continues.
        self.assertEqual([(row["kind"], row["text"]) for row in pending[0].stages[0].owed], [("message", "놓치지 않기")])
        with n.own():
            n.save("ready", history, pending, options)
        self.assertEqual(self.journal().load()[1][0].request.count("놓치지 않기"), 1)

    def test_a_continued_turn_sends_what_the_client_missed(self):
        self.cli("enable", "claude")
        self.state(claude={"mode": "hang"})
        proc = self.new_process("run", "로그인 기능 구현해줘")
        self.wait_turn("claude")
        proc.kill()
        proc.communicate(timeout=10)
        with self.journal().connect(True) as conn:
            sid = conn.execute("SELECT id FROM sessions").fetchone()[0]
            conn.execute("INSERT INTO inbox(sid,n,body) VALUES (?,1,?)", (sid, seal("놓치지 않기")))
        self.state()
        self.assertEqual(self.cli("retry", "--confirm-unknown")[0], 0)
        self.assertIn("놓치지 않기", self.turns("claude")[1]["prompt"])

    def test_a_plan_with_steps_from_an_earlier_version_still_loads(self):
        j = self.journal()
        plan = planner.Plan("로그인 기능 구현해줘", "code", "hard", "quality", [
            planner.Stage("코드 작성·수정", "code", "claude", None, None, True, False),
            planner.Stage("변경 검토", "review", "codex", None, None, False, False)])
        prior = [{"role": "코드 작성·수정", "provider": "claude", "text": "완료", "files": [], "denials": []}]
        with j.own():
            j.save("paused", [], (plan, 1, prior), {})
        _, (loaded, index, results), _ = self.journal().load()
        self.assertEqual((loaded, index, results), (plan, 1, prior))

    def test_nearly_full_original_and_closed_inbox(self):
        j = self.journal()
        plan = job("가" * (planner.MAX_REQUEST - 30))
        with j.own():
            j.save("running", [], (plan, 0, []), {}, route="답변")
            j.enqueue("첫 변경")
            with self.assertRaises(ConfigError):
                j.enqueue("너무 긴 메시지는 저장하지 않습니다")
            self.assertEqual(len(j.incoming(close=True)), 1)
            with self.assertRaises(ConfigError):
                j.enqueue("추가")

    def test_added_messages_stay_within_the_size_of_a_request(self):
        room = 2 * len(f"\n\n{planner.ADDED}\n") + 10
        for size, fits in ((planner.MAX_REQUEST - room, True), (planner.MAX_REQUEST - room + 1, False)):
            j, plan = self.journal(), job("가" * size)
            with self.subTest(fits=fits), j.own():
                j.save("running", [], (plan, 0, []), {}, route="답변")
                j.enqueue("12345")
                with contextlib.nullcontext() if fits else self.assertRaises(ConfigError):
                    j.enqueue("67890")
                planner.add_requests(plan, 0, [text for _, text in j.incoming(close=True)])
                self.assertLessEqual(len(plan.request), planner.MAX_REQUEST)

    def test_restore_bad_role_or_unknown_version_does_not_contact_service(self):
        j = self.journal()
        plan = job("질문")
        plan.stages[0].kind, plan.stages[0].write = "question", True
        with j.own():
            j.save("paused", [], (plan, 0, []), {})
        self.assertEqual(self.cli("retry")[0], USAGE)
        with j.connect(True) as conn:
            conn.execute("PRAGMA user_version=9")
        self.assertEqual(self.cli("resume")[0], USAGE)
        self.assertEqual(self.calls(), [])

    def test_ambiguous_add_target_requires_number(self):
        j, other = self.journal(), self.journal()
        plan = job("질문")
        with j.own(), other.own():
            for owner in (j, other):
                owner.save("running", [], (plan, 0, []), {}, route="답변")
            with self.assertRaises(ConfigError):
                self.journal().enqueue("잘못 보내면 안 됨")
            self.journal().enqueue("번호로 지정", other.sid)
            self.assertFalse(j.incoming())
            self.assertEqual(other.incoming()[0][1], "번호로 지정")

    def test_live_timeout_closes_descendants_and_preserves_state(self):
        self.cli("enable", "claude")
        self.state(claude={"mode": "tree"})
        code, _, err = self.cli("run", "중단 테스트", "--timeout", "0.025")
        self.assertEqual(code, app.FAILED)
        self.assertIn("제한 시간", err)
        child = int((self.bin / "grandchild.pid").read_text())
        end = time.monotonic() + 4
        while alive(child) and time.monotonic() < end:
            time.sleep(.05)
        self.assertFalse(alive(child))
        self.assertEqual(self.journal().sessions()[0]["state"], "uncertain")

    def test_model_effort_and_privilege_boundaries_in_session_key(self):
        keys = {key_for(planner.Stage("역할", "question", "codex", m, e, w, web))
                for m in ("gpt-A", "gpt-B") for e in ("low", "high")
                for w in (True, False) for web in (True, False)}
        self.assertEqual(len(keys), 16)
