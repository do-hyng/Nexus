"""A single chat turn with independent, read-only peers and the selected lead.

Only the lead runs through the normal task/approval path. The other calls have
private, short-lived client sessions. Only the chat lane commits their results.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import re
import time
from types import SimpleNamespace
from uuid import uuid4

from nexus_terminal import app, images, planner, providers, team
from nexus_terminal.config import ConfigError, PROVIDERS
from nexus_terminal.crew import Seat
from nexus_terminal.sessions import digest
from nexus_terminal.textutil import clip_middle, cut, public_text, redact

from . import room
from .locales.interface import RENAMED

INVALID = "참여 AI 설정을 확인할 수 없습니다. 설정 → Nexus → Assemble에서 다시 선택하세요."
REQUIRED = "Assemble에는 세 서비스가 모두 필요합니다. 설정 → 서비스 연결을 확인하세요."
CHANGED = "진행 중에 모델이나 서비스가 바뀌어 중단했습니다."
EMPTY = "참여 AI의 답변을 받지 못했습니다."
INCOMPLETE = "결과 검증을 끝내지 못했습니다. 변경한 파일을 확인하세요."
ISSUE = "검증에서 문제가 보고됐습니다. 결과 검증을 펼쳐 확인하세요."
UNKNOWN = "일부 검증 결과가 불확실합니다. 결과 검증을 펼쳐 확인하세요."
NO_REVIEWER = "작성에 참여하지 않은 AI가 없어 독립 검증을 건너뛰었습니다."
PASSED = "작성에 참여하지 않은 AI가 변경 내용을 검토했고 문제를 보고하지 않았습니다."
LABELS = {"proposal": "Assemble · 독립 의견", "review": "Assemble · 상호 검토",
          "response": "Assemble · 재답변", "verify": "Assemble · 결과 검증"}
STEPS = {name: step for step, name in LABELS.items()}  # which step a saved label names
STEPS.update({old: STEPS[new] for old, new in RENAMED.items() if new in STEPS})
# One line for each step, before the record and the user's own words. Who may change what is up to the permissions.
PROPOSE = "Your own opinion on this request, before anything is changed."
REVIEW = ("Check the other two opinions. End with one line that names who should answer your objections, "
          "for example REPLY: codex, agy or REPLY: none.")
RESPOND = "Answer these objections to your opinion."
VERIFY = ("Check the result of this request in the files. End with exactly one line: VERDICT: PASS, VERDICT: ISSUE or VERDICT: UNKNOWN.")
SUMMARIZE = "[Nexus meeting · final]\nWhat all three AIs said about the request below:"
SPOKEN = 40_000  # characters of their statements in the last step. Each gets a fair share, so a short one stays whole.
HISTORY = 16_500  # characters of the chat so far, as much as another AI gets that takes over a long chat


def settings(cfg, snapshot):
    """Refuse damaged selections rather than quietly sending to a default model."""
    if "meeting" in cfg and cfg["meeting"] != team.meeting_choice(cfg):
        raise planner.PlanError(INVALID)
    if not all(cfg["providers"][p]["enabled"] for p in PROVIDERS):
        raise planner.PlanError(REQUIRED)
    return {**cfg, "meeting": snapshot or team.meeting_choice(cfg)}


def prepare(session, plan, cfg, lead_client, retry):
    """Resolve every participant before any part of the request can leave the app."""
    stage = plan.stages[0]
    saved = plan.meeting if retry else None
    if retry and (not isinstance(saved, dict) or saved.get("lead") != stage.provider
                  or not isinstance(saved.get("members"), dict) or set(saved["members"]) != set(PROVIDERS)):
        raise planner.PlanError(INVALID)
    if not all(cfg["providers"][p]["enabled"] for p in PROVIDERS):
        raise planner.PlanError(REQUIRED)
    choices = saved["members"] if saved else team.meeting_choice(cfg)["members"]
    clients, members = {}, {}
    for name in PROVIDERS:
        if name == stage.provider:
            clients[name] = lead_client
            model, effort = stage.model, stage.effort
        else:
            clients[name] = app.PreparedClient.current(name)
            selected = choices[name]
            if not isinstance(selected, dict) or selected.get("provider") != name:
                raise planner.PlanError(INVALID)
            models = session.catalog(name)
            if clients[name].changed(app.PreparedClient.current(name)):
                raise ConfigError(app.PREPARED_CHANGED)
            try:
                model, effort = providers.pick_model(
                    name, models, "balanced", "medium", selected["model"], selected["effort"],
                    allowed=cfg["providers"][name].get("allowed_models"))
            except ValueError as exc:
                raise planner.PlanError(str(exc)) from exc
        members[name] = {"provider": name, "model": model, "effort": effort}
    if saved and saved["members"] != members:
        raise planner.PlanError(INVALID)
    if not saved:
        plan.meeting = {"lead": stage.provider, "members": members}
    return clients


def requested(review, reviewer):
    """An omitted or malformed routing line must not silence a peer's objection."""
    match = re.search(r"(?im)^REPLY:\s*([^\n]+)\s*\Z", review)
    peers = set(PROVIDERS) - {reviewer}
    if not match:
        return peers
    targets = {v.strip().lower() for v in match[1].split(",")}
    if targets == {"none"}:
        return set()
    return targets if targets and targets <= peers else peers


def verdict(check):
    """How a check ended: "pass", "issue" or "unknown". None unless its last line is exactly the one it was asked for.

    Anything before that line is an explanation, and can quote an earlier verdict."""
    match = re.fullmatch(r"(?ai)VERDICT:[ \t]*(PASS|ISSUE|UNKNOWN)", check.rstrip().rpartition("\n")[2])
    return match and match[1].lower()


def payload(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def history(rows):
    """Only public, credential-filtered words, the newest turn first. Peers have no access to the lead's recall tool."""
    latest, space = [], HISTORY
    for number, turn in rows:
        if turn.get("request") == planner.COMPACT:
            continue
        body = images.named("\n".join(f"{author}: {text}" for author, text in room.public_messages(turn, helper=True)))
        if body:
            line = f"[Turn {number}]\n" + clip_middle(body, min(space, max(2200, space // 2)))
            latest.append(line)
            space -= len(line) + 2
            if space < 280:
                break
    return room.HEAD + "\n" + "\n\n".join(reversed(latest)) if latest else ""


class Conference:
    def __init__(self, session, plan, folder, status, clients):
        self.session, self.plan, self.folder = session, plan, folder
        self.lead = plan.stages[0].provider
        self.clients, self.status = clients, {self.lead: status} if status else {}
        self.seats = {}
        self.members = plan.meeting["members"]
        self.turn = session.turn
        self.record = {}
        self.context = self.request = ""

    def ready(self, names):
        for name in names:
            if self.session.cancelled():
                raise KeyboardInterrupt
            if name not in self.status:
                _, status, reason = self.session._ready(self.stage(name, "proposal"), self.clients[name])
                if reason:
                    return providers.LABELS[name] + " · " + reason
                self.status[name] = status
            seat = self.seats[name] = Seat(name, self.session.journal)
            self.session.peer_rights(seat.pool, name)
            if reason := seat.pool.incompatibility(self.status[name], self.stage(name, "proposal")):
                return providers.LABELS[name] + " · " + reason
        return None

    def stage(self, name, phase):
        return planner.Stage(LABELS[phase], "research", **self.members[name], write=False, web=True)

    def close(self):
        for seat in self.seats.values():
            seat.pool.close(force=True)
        self.seats.clear()

    def discuss(self):
        try:
            if reason := self.ready(PROVIDERS):
                return reason
            session, plan = self.session, self.plan
            if reason := session.pool.incompatibility(self.status[self.lead], plan.stages[0]):
                return providers.LABELS[self.lead] + " · " + reason
            # All three get the same public history. No private lead link, partial
            # answer or other participant's proposal can enter this snapshot.
            context = session.meeting_history()
            rules = team.standing(session.meeting_instructions)
            self.context = "\n\n".join(filter(None, (rules, context)))
            self.request = "[User request]\n" + session.restated(plan)
            key = digest(self.context + "\n\n" + self.request)
            if plan.meeting.get("topic") != key or not session.preserve:
                plan.meeting.pop("rounds", None)
            if session.preserve:
                plan.meeting["topic"] = key
                self.record = plan.meeting.setdefault("rounds", {})
            if problem := self.round("proposal", {p: (PROPOSE, "") for p in PROVIDERS}):
                return problem
            proposals = self.record["proposal"]
            reviews = {p: (REVIEW, "[The other opinions]\n" + payload({q: proposals[q] for q in PROVIDERS if q != p}))
                       for p in PROVIDERS}
            if problem := self.round("review", reviews):
                return problem
            objections = self.record["review"]
            replies = {}
            for p in PROVIDERS:
                relevant = {q: objections[q] for q in PROVIDERS if p in requested(objections[q], q)}
                if relevant:
                    replies[p] = RESPOND, "[Objections]\n" + payload(relevant)
            if replies and (problem := self.round("response", replies)):
                return problem
            said = iter(cut([text for step in self.record.values() for text in step.values()], SPOKEN))
            shares = {phase: {name: next(said) for name in step} for phase, step in self.record.items()}
            self.turn.discussion = SUMMARIZE + "\n" + payload(shares) + "\n\n"
            return None
        finally:
            self.close()

    def verify(self, result):
        """Review observed file changes independently, without re-running the user's action."""
        turn = self.turn
        paths = list(dict.fromkeys([*result.files, *turn.interrupted_files, *turn.files, *turn.unsure]))
        if not paths:
            return None
        authors = {event.get("provider") for _, kind, event in turn.events
                   if kind == "helper" and isinstance(event, dict) and event.get("changed")}
        if result.files or turn.interrupted_files or not authors:
            authors.add(self.lead)
        reviewers = [p for p in PROVIDERS if p not in authors]
        if not reviewers:
            return NO_REVIEWER
        try:
            if self.ready(reviewers):
                return INCOMPLETE
            self.context = team.standing(self.session.meeting_instructions)
            self.request = "[User request]\n" + self.session.restated(self.plan)
            reported = "[Reported result]\n" + payload({
                "files": [public_text(p, strict=True) for p in paths[:80]], "more_files": len(paths) > 80,
                "reported_result": clip_middle(public_text(result.text, strict=True), team.REPORT_LIMIT)})
            error = self.round("verify", {p: (VERIFY, reported) for p in reviewers})
            findings = [verdict(text) for text in self.record["verify"].values()]
            if "issue" in findings:
                return ISSUE
            if error:
                return INCOMPLETE
            if (len(paths) > 80 or any(found != "pass" for found in findings)
                    or any(kind == "helper" and isinstance(row, dict) and row.get("role") == LABELS["verify"]
                           and row.get("state") != "done" for _, kind, row in turn.events)):
                return UNKNOWN
            return PASSED
        finally:
            self.close()

    def round(self, phase, prompts):
        """Barrier between phases. A slow participant never sees a faster peer's current reply."""
        s = self.session
        finished = self.record.setdefault(phase, {})
        calls = []
        for name, (step, material) in prompts.items():
            if name in finished:
                continue
            if s.cancelled():
                raise KeyboardInterrupt
            stage = self.stage(name, phase)
            ident = "meeting-" + uuid4().hex
            seat = self.seats[name]
            intro = f"[Nexus meeting · {phase}]\n{step}"
            # After retry, process expiry or login change a fresh client needs its
            # original input and its own previous claim as well as the new material.
            prior = {k: v[name] for k, v in self.record.items() if name in v}
            previous = seat.pool.hot.get(name)
            def prompt(seat=seat, name=name, intro=intro, prior=prior, material=material, previous=previous):
                if not (previous is None or seat.pool.hot.get(name) is not previous or not seat.journal.links):
                    return "\n\n".join(filter(None, (intro, material)))
                place = team.listing(self.folder) if name == "agy" else ""
                # The user's own words come last, as in every other message. The answer then also keeps to their language.
                return "\n\n".join(filter(None, (intro, self.context, place, prior and "[Your earlier statements]\n" + payload(prior),
                                                 material, self.request)))
            calls.append((ident, stage, seat, prompt))
        if not calls:
            return None
        error = None
        with ThreadPoolExecutor(len(calls), thread_name_prefix="nexus-meeting") as executor:
            work = {}
            for ident, stage, seat, prompt in calls:
                s.keep_place(self.turn, ident, stage)
                s.send_event("helper", {"turn": self.turn, "id": ident, "state": "running", "stage": stage})
                work[executor.submit(self.speak, ident, stage, seat, prompt)] = ident, stage
            for future in as_completed(work):
                ident, stage = work[future]
                result, elapsed, identity, echo = future.result()
                name = stage.provider
                speech = clip_middle(public_text(result.text, strict=True).strip(), team.REPORT_LIMIT) if result.ok else ""
                if speech:
                    finished[name] = speech
                elif not error:
                    reason = s._reason(result) if not result.ok else EMPTY
                    error = providers.LABELS[name] + " · " + reason
                self.report(ident, stage, result, elapsed, identity, speech, echo)
        if s.cancelled():
            raise KeyboardInterrupt
        if phase != "verify":
            # A paused job keeps usage even when the user opted out of saving contributions.
            self.plan.spent = list(self.turn.usage)
            if s.preserve:
                s._save_job("ready")
        return error

    def speak(self, ident, stage, seat, prompt):
        s, pool, name = self.session, seat.pool, stage.provider
        start = time.monotonic()
        identity = None
        def account(provider, value, changed):
            nonlocal identity
            identity = value
            s.send_event("identity", (provider, value))

        def tokens(provider, usage):
            s.send_event("tokens", {"turn": self.turn, "provider": provider, "helper": ident,
                                    "model": stage.model, "role": stage.role, "usage": usage})

        pool.on_account, pool.on_tokens = account, tokens
        reports = s.follow(pool, SimpleNamespace(id=ident, stage=stage, records=self.turn, crew=s.crew))
        try:
            pref = s.config()["providers"][name]
            allowed = pref.get("allowed_models")
            if not pref["enabled"] or not providers.model_allowed(name, stage.model, allowed):
                raise ConfigError(CHANGED)
            result = pool.run(stage, self.folder, seat.journal, self.status[name], prompt,
                              progress=lambda text: None, timeout=s.timeout, take=lambda close: [],
                              checkpoint=lambda: None, cancelled=s.cancelled)
            reported = result.model
            if name == "claude" and stage.model and reported and providers.reported_as(stage.model, reported):
                reported = stage.model
            if result.ok and not providers.model_allowed(name, reported, allowed):
                result.ok, result.kind, result.detail = False, "switched", CHANGED
        except KeyboardInterrupt:
            result = providers.Result(False, "cancel")
        except (ConfigError, OSError, RuntimeError, ValueError) as exc:
            result = providers.Result(False, "unfinished", detail=redact(str(exc))[:300])
        return result, time.monotonic() - start, identity, reports(result.text, follows=True) if result.ok else 0

    def report(self, ident, stage, result, elapsed, identity, speech, echo):
        s = self.session
        state = ("limited" if result.denials else "done") if speech else "stopped" if result.kind == "cancel" else "failed"
        row = dict(helper=ident, provider=stage.provider, role=stage.role, model=result.model or stage.model,
                   effort=stage.effort, ok=bool(speech), state=state, elapsed=round(elapsed, 2),
                   usage=dict(result.usage), files=0, speech=speech, reason="" if speech else redact(result.detail))
        self.turn.usage.append({k: row[k] for k in ("role", "provider", "model", "usage")})
        self.turn.events.append((len(self.turn.capture), "helper", row))
        s.send_event("helper", {"turn": self.turn, "id": ident, "stage": stage, "state": "done", "echo": echo,
                                "answer": {**row, "files": []}, "limits": result.limits, "identity": identity})
