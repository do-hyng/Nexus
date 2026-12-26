"""Run the engine in its own process, so tests can crash, resume and join a live turn."""
import argparse
import sys
from pathlib import Path

from nexus_terminal import app, providers, team
from nexus_terminal.config import ConfigError, ConfigStore
from nexus_terminal.planner import PlanError
from nexus_terminal.sessions import Journal

USAGE = 2


class Session(app.Session):
    additions = ()

    def notify(self, event, **data):
        if event == "checkpoint" and data["state"] == "running" and self.additions:
            texts, self.additions = self.additions, ()
            for text in texts:
                Journal(self.store.path, self.cwd).enqueue(text)
        elif event == "result":
            print(data["result"].text, providers.cache_stats(data["stage"].provider, data["result"].usage or {}))
        elif event == "progress":
            print(data["text"])
        elif event == "stopped":
            print(data["reason"], file=sys.stderr)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("command", choices=("enable", "disable", "run", "retry", "resume", "add"))
    parser.add_argument("words", nargs="*")
    for name in ("provider", "model", "effort", "session"):
        parser.add_argument("--" + name)
    parser.add_argument("--add", action="append", default=[])
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--confirm-unknown", action="store_true")
    args = parser.parse_args()
    store = ConfigStore(args.config)
    if args.command in ("enable", "disable"):
        store.update(lambda d: [d["providers"][p].update(enabled=args.command == "enable") for p in args.words])
        return app.OK
    session = Session(store, str(Path.cwd()), args.timeout)
    session.additions = args.add
    try:
        if args.command == "add":
            session.journal.enqueue(args.words[0], args.session)
            return app.OK
        if args.command != "run" or args.session:
            session.restore(args.session or "last")
        if args.command == "resume":
            return app.OK
        if args.command == "retry":
            if not session.pending:
                return USAGE
            return session.execute(*session.pending, confirm_unknown=args.confirm_unknown)
        code = app.OK
        for text in args.words:
            cfg = session.config()
            plan = team.make_plan(text, cfg, session.enabled(cfg), session.catalog, access="auto" if args.write else "read",
                                  provider=args.provider, model=args.model, effort=args.effort)
            code = code or session.execute(plan)
        return code
    except (ConfigError, PlanError) as exc:
        print(exc, file=sys.stderr)
        return USAGE
    finally:
        session.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
