"""Reproducible offline checks for durable state, handoffs, accounting and ownership."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from unittest import mock

from nexus_terminal import app, planner, providers
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal, seal, unseal
from nexus_terminal.tests import test_nexus_terminal as baseline
from nexus_terminal.workers import key_for

alive = baseline.EndToEndTests.alive


class Continuity(baseline.Base):
    def test_answer_only_and_additional_request_are_not_code(self):
        for request in ("도구 없이 P0만 답하세요. 추가 요청이 들어오면 마지막 지시를 따르세요.",
                        "도구 사용 없이 답변에 기호 추가해줘", "추가 요청은 어떤 식으로 처리해?"):
            self.assertEqual(planner.classify(request)[0], ["question"])
        for request in ("검색 도구를 추가해줘", "앱에 기능 추가해줘", "모델을 5.6으로 바꿔줘",
                        "코드 app.py 수정해줘", "버튼 추가 요청"):
            self.assertIn("code", planner.classify(request)[0])

    def test_forthcoming_docs_are_out_of_scope_for_both_code_checks(self):
        plan = planner.make_plan("로그인 기능 구현해줘. README 문서도 작성해줘",
                                 ["codex", "claude", "agy"], lambda _: [], {})
        for n in (1, 3):
            text = planner.build_prompt(plan, n, [], [])
            self.assertIn("문서의 존재와 내용은 이번 판정에서 제외", text)
            self.assertIn("이번 판정 범위", text)
            self.assertIn("NEXUS_VERDICT", text)
        self.assertNotIn("이번 판정 범위", planner.build_prompt(plan, 4, [], []))
        docs = planner.make_plan("README 문서 작성해줘", ["codex"], lambda _: [], {}, strategy="quality")
        self.assertNotIn("이번 판정 범위", planner.build_prompt(docs, 1, [], []))

    def journal(self, path=None):
        with mock.patch.dict(os.environ, self.env):
            return Journal(self.config, str(path or self.project))

    def new_process(self, *args):
        proc = subprocess.Popen([sys.executable, "-B", "-m", "nexus_terminal", "--config", str(self.config),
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
        while time.monotonic() - start < 12:
            rows = self.turns(name)
            if len(rows) >= num:
                return rows[num - 1]
            time.sleep(0.04)
        self.fail(f"no turn {name} {num}")

    def test_hot_reuse_cold_resume_and_reset_all_providers(self):
        for name in ("codex", "claude", "agy"):
            with self.subTest(name=name):
                self.cli("enable", name)
                rc, out, err = self.cli(stdin="첫질문\ny\n그다음질문\ny\n/종료\n")
                self.assertEqual(rc, app.OK, err)
                first, second = self.turns(name)
                self.assertEqual((first["sid"], first["pid"]), (second["sid"], second["pid"]))
                self.assertNotIn("첫질문", second["prompt"])
                self.assertFalse(alive(second["pid"]))
                self.assertEqual(out.count("90/120 (75.00%)"), 2)
                j = self.journal()
                self.assertEqual(j.sessions()[0]["state"], "done")
                before = len(self.calls())
                self.assertEqual(self.cli("resume")[0], app.OK)
                self.assertEqual(len(self.calls()), before)
                self.assertEqual(self.cli("run", "계속질문", "--session", "last", "--yes")[0], app.OK)
                third = self.turns(name)[2]
                self.assertEqual(first["sid"], third["sid"])
                self.assertNotEqual(first["pid"], third["pid"])
                self.assertNotIn("[이전 대화", third["prompt"])
                self.assertEqual(self.cli(stdin="/복구\n/새대화\n새질문\ny\n/종료\n")[0], app.OK)
                self.assertNotEqual(self.turns(name)[3]["sid"], first["sid"])
                self.cli("disable", name)

    def test_interactive_two_additions_in_same_window(self):
        for name in ("claude", "codex", "agy"):
            with self.subTest(name=name):
                # Do not carry enabled providers or session history into the next subtest.
                self.config = self.tmp / name / "config.json"
                self.assertEqual(self.cli("enable", name)[0], 0)
                behavior = {"delay": 0.25} if name == "agy" else {"mode": "await_addition"}
                self.state(**{name: behavior})
                code, out, err = self.cli(stdin="첫 질문\ny\n/추가 첫 변경\n/add 둘째 변경\n/종료\n")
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

    def test_queued_claude_results_are_joined_before_review(self):
        self.cli("enable", "claude", "codex")
        self.state(claude={"mode": "queued", "delay": 0.25})
        rc, out, err = self.cli(stdin="로그인 기능 구현해줘\ny\n/추가 검증도 추가해줘\n/종료\n")
        self.assertIn("남은 입력", out)
        self.assertEqual([r["name"] for r in self.turns()], ["claude", "claude", "codex"], out + err)
        self.assertIn("검증도 추가해줘", self.turns("codex")[0]["prompt"])
        self.assertEqual(self.turns("claude")[0]["pid"], self.turns("claude")[1]["pid"])

    def test_two_separate_external_additions_and_no_second_owner(self):
        self.cli("enable", "claude")
        self.state(claude={"delay": 2.8})
        proc = self.new_process("run", "기본 작업", "--yes", "--type", "question")
        turn = self.wait_turn("claude")
        j = self.journal()
        target = j.sessions()[0]["id"]
        self.assertEqual(self.cli("add", "추가 메시지 A", "--session", target)[0], app.OK)
        self.assertEqual(self.cli("resume", target)[0], app.USAGE)
        self.assertEqual(self.cli("add", "추가 메시지 B")[0], app.OK)
        out, err = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, app.OK, (out + err).decode())
        joins = [r for r in self.calls("claude") if "addition" in r]
        self.assertEqual(len(joins), 2)
        self.assertEqual({r["pid"] for r in joins}, {turn["pid"]})
        self.assertIn("메시지 A", joins[0]["addition"])
        self.assertIn("메시지 B", joins[1]["addition"])
        self.assertEqual(self.cli("add", "늦은 입력")[0], app.USAGE)

    def test_review_interrupted_goes_back_to_same_author(self):
        self.cli("enable", "claude", "codex", "agy")
        self.state(codex={"delay": 1.5})
        proc = self.new_process("run", "로그인 기능 구현하고 README 문서도 작성해줘", "--yes")
        review = self.wait_turn("codex")
        self.assertEqual(self.cli("add", "수정 사항 반영")[0], app.OK)
        out, err = proc.communicate(timeout=22)
        self.assertEqual(proc.returncode, app.OK, (out + err).decode())
        calls = self.turns()
        self.assertEqual([c["name"] for c in calls], ["claude", "codex", "claude", "codex", "agy"])
        self.assertEqual(calls[0]["sid"], calls[2]["sid"])
        self.assertEqual(calls[0]["pid"], calls[2]["pid"])
        self.assertFalse(alive(review["pid"]))
        for t in calls[2:]:
            self.assertIn("수정 사항 반영", t["prompt"])
        self.assertNotIn("로그인 기능 구현", calls[2]["prompt"])

    def test_cold_resume_retry_skips_completed_author_then_docs(self):
        self.cli("enable", "claude", "codex", "agy")
        self.state(codex={"mode": "quota"})
        self.assertEqual(self.cli("run", "로그인 기능 구현하고 README 문서 작성해줘", "--yes")[0], app.FAILED)
        j = self.journal()
        _, pending, _ = j.load()
        self.assertEqual(j.state, "paused")
        self.assertEqual(pending[1], 1)
        self.assertEqual(len(pending[2]), 1)
        self.assertEqual(self.cli("run", "새로운 요청", "--session", "last", "--yes")[0], app.DECLINED)
        self.state()
        rc, _, err = self.cli("retry", "--yes")
        self.assertEqual(rc, app.OK, err)
        self.assertEqual([c["name"] for c in self.turns()], ["claude", "codex", "codex", "agy"])
        self.assertEqual(self.cli("retry", "--yes")[0], app.USAGE)
        self.assertEqual(j.sessions()[0]["state"], "done")

    def test_crash_unknown_and_explicit_retry(self):
        self.cli("enable", "claude")
        self.state(claude={"mode": "hang"})
        proc = self.new_process("run", "로그인 기능 구현해줘", "--yes", "--strategy", "fast")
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
        self.assertEqual(self.cli("retry", "--yes")[0], app.DECLINED)
        self.assertEqual(self.cli("add", "몰래 보내지 않음")[0], app.USAGE)
        self.assertEqual(len(self.turns()), 1)
        self.assertEqual(self.cli("retry", "--confirm-unknown", "--yes")[0], 0)
        self.assertEqual(len(self.turns()), 2)

    def test_author_and_readonly_reviewer_are_isolated(self):
        self.cli("enable", "codex")
        self.assertEqual(self.cli("run", "로그인 기능 구현해줘", "--yes", "--strategy", "quality")[0], app.OK)
        a, b = self.turns()
        self.assertNotEqual(a["sid"], b["sid"])
        self.assertEqual([r["scope"] for r in self.calls() if "scope" in r], ["workspace-write", "read-only"])

    def test_changed_account_and_changed_native_id_refused(self):
        for name in ("codex", "claude", "agy"):
            with self.subTest(name=name):
                self.cli("enable", name)
                self.state()
                self.assertEqual(self.cli("run", "일반 질문", "--yes")[0], 0)
                self.state(**{name: {"user": "different"}})
                rc, _, err = self.cli("run", "이어가기", "--session", "last", "--yes")
                self.assertEqual(rc, app.FAILED)
                self.assertIn("계정", err)
                self.assertEqual(len(self.turns(name)), 1)
                self.state(**{name: {"mode": "badid"}})
                rc, _, err = self.cli("retry", "--yes")
                self.assertEqual(rc, app.FAILED)
                self.assertIn("다른 대화", err)
                self.cli("disable", name)

    def test_mismatched_claude_result_and_bad_sandbox_fail_closed(self):
        self.cli("enable", "claude", "codex")
        self.state(claude={"mode": "mismatch"}, codex={"mode": "network"})
        self.assertEqual(self.cli("run", "질문", "--yes", "--provider", "claude")[0], app.FAILED)
        self.assertEqual(self.cli("run", "질문", "--yes", "--provider", "codex")[0], app.FAILED)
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

    def test_unread_addition_recovered_once(self):
        j = self.journal()
        job = planner.make_plan("첫 질문", ["codex"], lambda _: [], {})
        with j.own():
            j.save("running", [], (job, 0, []), {}, route="답변")
            j.enqueue("놓치지 않기")
        n = self.journal()
        history, pending, options = n.load()
        self.assertEqual(n.state, "uncertain")
        self.assertIn("놓치지 않기", pending[0].request)
        with n.own():
            n.save("ready", history, pending, options)
        self.assertEqual(self.journal().load()[1][0].request.count("놓치지 않기"), 1)

    def test_review_inbox_survives_crash_with_same_writer(self):
        j = self.journal()
        plan = planner.make_plan("로그인 기능 구현해줘", ["codex", "claude"], lambda _: [], {})
        prior = [{"role": "코드 작성", "provider": "claude", "text": "완료", "files": [], "denials": []}]
        with j.own():
            j.save("running", [], (plan, 1, prior), {}, route="변경 검토")
            j.enqueue("첫 변경")
            j.enqueue("둘째 변경")
        recovered = self.journal()
        _, pending, _ = recovered.load()
        plan, index, results = pending
        self.assertEqual(results, prior)
        self.assertEqual(index, 1)
        self.assertEqual(plan.stages[index].provider, "claude")
        self.assertEqual(plan.stages[index].addition, "첫 변경\n\n둘째 변경")
        self.assertEqual(plan.stages[index+1].kind, "review")
        with recovered.own():
            recovered.save("ready", [], pending, {})
            self.assertEqual(recovered.incoming(), [])
        self.assertEqual(len(self.journal().load()[1][0].stages), 5)

    def test_nearly_full_original_and_closed_inbox(self):
        j = self.journal()
        plan = planner.make_plan("가" * (planner.MAX_REQUEST - 30), ["codex"], lambda _: [], {})
        with j.own():
            j.save("running", [], (plan, 0, []), {}, route="답변")
            j.enqueue("첫 변경")
            with self.assertRaises(ConfigError):
                j.enqueue("너무 긴 메시지는 저장하지 않습니다")
            self.assertEqual(len(j.incoming(close=True)), 1)
            with self.assertRaises(ConfigError):
                j.enqueue("추가")

    def test_restore_bad_role_or_unknown_version_does_not_contact_service(self):
        j = self.journal()
        plan = planner.make_plan("질문", ["codex"], lambda _: [], {})
        plan.stages[0].write = True
        with j.own():
            j.save("paused", [], (plan, 0, []), {})
        self.assertEqual(self.cli("retry", "--yes")[0], app.USAGE)
        with j.connect(True) as conn:
            conn.execute("PRAGMA user_version=9")
        self.assertEqual(self.cli("resume")[0], app.USAGE)
        self.assertEqual(self.calls(), [])

    def test_ambiguous_add_target_requires_number(self):
        j, other = self.journal(), self.journal()
        job = planner.make_plan("질문", ["codex"], lambda _: [], {})
        with j.own(), other.own():
            for owner in (j, other):
                owner.save("running", [], (job, 0, []), {}, route="답변")
            with self.assertRaises(ConfigError):
                self.journal().enqueue("잘못 보내면 안 됨")
            self.journal().enqueue("번호로 지정", other.sid)
            self.assertFalse(j.incoming())
            self.assertEqual(other.incoming()[0][1], "번호로 지정")

    def test_live_timeout_closes_descendants_and_preserves_state(self):
        self.cli("enable", "claude")
        self.state(claude={"mode": "tree"})
        code, _, err = self.cli("run", "중단 테스트", "--yes", "--timeout", "0.025")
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
