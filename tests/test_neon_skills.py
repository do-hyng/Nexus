"""Offline native-skill permissions for the default Neon records workflow.

Exercise the real CLI/controller and inspect the fake provider's actual launch;
this verifies the permission contract, not live provider skill selection.
"""
from pathlib import Path

from autodispatch import gitops, tasks
from autodispatch.adapters import agy
from test_role_flow import Harness
from test_thin import delegate


def test_context_only_record_keeps_native_skills_without_live_project_access(tmp_path, monkeypatch):
    home = tmp_path / "fake home"
    skill_roots = []
    for relative in (".gemini/config/skills", ".gemini/antigravity-cli/skills", ".gemini/skills"):
        root = home / relative
        skill = root / "records" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: records\ndescription: Write factual records.\n---\n", encoding="utf-8")
        skill_roots.append(root.resolve().as_posix())
    monkeypatch.setattr(agy, "_user_home", lambda: home)

    h = Harness(tmp_path)
    try:
        facts = tmp_path / "verified-facts.txt"
        facts.write_text("Observed test outcome: passed.\n", encoding="utf-8")
        before = gitops.worktree_fingerprint(h.repo)
        h.start_controller()
        exit_code, result = delegate(
            h, "record", "CMD:DOCS|docs/WORKLOG.md|Observed test outcome: passed.\\n",
            context_files=[str(facts)], context_only=True)
        assert exit_code == 0 and result["ok"] is True and result["context_only"] is True, result

        launches = h.launches()
        assert [launch["provider"] for launch in launches] == ["agy"]
        launch = launches[0]
        reader = h.ctx.task_dir(result["session"]) / "record-reader"
        shared = Path(h.store.task(result["session"])["shared_dir"])
        assert tasks.workspace_key(launch["cwd"]) == tasks.workspace_key(str(reader))
        argv = launch["argv"]
        added = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--add-dir"]
        assert {tasks.workspace_key(path) for path in added} == {
            tasks.workspace_key(str(shared)), *(tasks.workspace_key(root) for root in skill_roots)}
        assert "--disable-slash-commands" not in argv
        assert argv[argv.index("--model") + 1] == "gemini-4-neon-xhigh"
        assert argv[argv.index("--effort") + 1] == "xhigh"

        settings = launch["settings"]
        allow, deny = settings["permissions"]["allow"], settings["permissions"]["deny"]
        # Exact scope catches wildcard/home grants that would also expose the live project.
        assert set(allow) == {
            f"read_file({reader.resolve().as_posix()}/**)",
            f"read_file({shared.resolve().as_posix()}/**)",
            *(f"read_file({root}/**)" for root in skill_roots),
        }
        assert f"read_file({h.repo.resolve().as_posix()}/**)" not in allow
        assert tasks.workspace_key(str(h.repo)) not in {tasks.workspace_key(path) for path in added}
        for rule in ("write_file(*)", "command(*)", "execute_url(*)", "read_url(*)", "mcp(*)",
                     "read_file(**/.env)"):
            assert rule in deny
        for root in skill_roots:
            assert f"write_file({root})" in deny and f"write_file({root}/**)" in deny
        assert settings["allowNonWorkspaceAccess"] is False and settings["useG1Credits"] is False
        assert gitops.worktree_fingerprint(h.repo) == before
        assert not (h.repo / "docs" / "WORKLOG.md").exists()
    finally:
        h.close()
