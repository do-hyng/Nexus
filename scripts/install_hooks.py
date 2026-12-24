"""Install the three reviewed gate files locally. Never replace a different hook."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
FILES = (".githooks/pre-push", "scripts/pre_push_check.py", "scripts/check_repository.py")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True, encoding="utf8").strip()


def main():
    if sys.argv[1:] not in ([], ["--install"]):
        raise SystemExit("Run without options to preview, then pass --install.")
    location = ROOT / git("rev-parse", "--git-path", "hooks")
    if location.resolve() != ROOT / ".git" / "hooks" or location.is_symlink():
        raise SystemExit("Custom hooks path. Review and install manually.")
    if Path(git("rev-parse", "--show-toplevel")).resolve() != ROOT:
        raise SystemExit("Not in a standalone checkout.")
    plans = []
    for relative in FILES:
        src = ROOT / relative
        dest = location / src.name
        if src.resolve() != src or not src.is_file() or dest.resolve() != dest:
            raise SystemExit("Unexpected file path.")
        digest = hashlib.sha256(src.read_bytes()).hexdigest()
        print(src.name, digest)
        if os.path.lexists(dest) and (not dest.is_file() or dest.read_bytes() != src.read_bytes()):
            raise SystemExit("Different hook found. Preserve it and review both versions before updating.")
        plans.append((src, dest))
    if "--install" not in sys.argv:
        return
    location.mkdir(exist_ok=True)
    if any(dst.is_file() for _, dst in plans):
        backup = Path(tempfile.mkdtemp(dir=location.parent, prefix="hook-backup-"))
        for _, dst in plans:
            if dst.is_file():
                shutil.copy2(dst, backup / dst.name)
    for src, dest in reversed(plans):
        if not dest.exists():
            with dest.open("xb") as stream:
                stream.write(src.read_bytes())
        if src.read_bytes() != dest.read_bytes():
            raise SystemExit("Hook verification failed.")
        if src.name == "pre-push":
            dest.chmod(0o755)
    print("Verified the local pre-push hook and both helpers.")


if __name__ == "__main__":
    main()
