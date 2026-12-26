"""Check the two Windows downloads before publishing or using them."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path, PurePosixPath
import re
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from nexus_desktop import __version__  # noqa: E402


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def verify(folder: Path, tag: str) -> dict[str, str]:
    require(
        tag == "v" + __version__ and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag),
        "Tag and application version differ",
    )
    stem = "Nexus-v" + __version__
    msi = stem + "-Setup.msi"
    portable = stem + "-portable-x64.zip"
    names = {msi, portable, "SHA256SUMS.txt"}
    items = list(folder.iterdir())
    require(
        {i.name for i in items} == names and all(i.is_file() and not i.is_symlink() for i in items),
        "Unexpected release files",
    )
    hashes = {name: hashlib.sha256((folder / name).read_bytes()).hexdigest() for name in sorted(names)}
    lines = (folder / "SHA256SUMS.txt").read_text(encoding="ascii").splitlines()
    require(
        len(lines) == 2 and set(lines) == {hashes[n] + "  " + n for n in (msi, portable)},
        "Wrong release digest",
    )
    with (folder / msi).open("rb") as f:
        require(f.read(8) == bytes.fromhex("d0cf11e0a1b11ae1"), "Invalid MSI header")
    with zipfile.ZipFile(folder / portable) as z:
        required = {
            "Nexus/Nexus.exe",
            "Nexus/_internal/nexus_desktop/README.md",
            "Nexus/_internal/nexus_desktop/README.ko.md",
            "Nexus/_internal/notices/Nexus.md",
            "Nexus/_internal/notices/Third-party.txt",
            "Nexus/_internal/notices/LGPL-3.0-only.txt",
            "Nexus/_internal/notices/GPL-3.0-only.txt",
            "Nexus/_internal/notices/Qt-Sources.md",
            "Nexus/_internal/notices/Python.txt",
            "Nexus/_internal/notices/PyInstaller-COPYING.txt",
        }
        require(required.issubset(z.namelist()), "Missing application files or license notices")
        seen = set()
        require(sum(i.file_size for i in z.infolist()) < 640 * 1024**2, "Unexpected package size")
        for item in z.infolist():
            path = PurePosixPath(item.filename)
            require(
                item.filename == path.as_posix()
                and item.filename.startswith("Nexus/")
                and ".." not in path.parts
                and not set(item.filename) & set("\\:")
                and (item.external_attr >> 16) & 0o170000 != 0o120000,
                "Unsafe ZIP entry",
            )
            key = item.filename.casefold()
            require(
                key not in seen and not any(x.endswith((".", " ")) for x in path.parts),
                "Duplicate or ambiguous file",
            )
            seen.add(key)
            require(
                path.name.casefold() not in {"config.json", "credentials.json", "auth.json", ".env"}
                and not set(part.lower() for part in path.parts) & {".git", ".state", ".runtime", "sessions"}
                and path.suffix.lower()
                not in {".sqlite", ".sqlite3", ".db", ".pem", ".key", ".log", ".jsonl", ".lnk"},
                "Unexpected local data in the archive",
            )
        require(z.testzip() is None, "Corrupt portable ZIP")
        require(
            z.read("Nexus/_internal/notices/Nexus.md") == (ROOT / "LICENSE.md").read_bytes(),
            "Bundled Nexus license differs from the source",
        )
        require(z.read("Nexus/Nexus.exe")[:2] == b"MZ", "Invalid executable")
        for guide in ("README.md", "README.ko.md"):
            require(
                z.read("Nexus/_internal/nexus_desktop/" + guide) == (ROOT / "nexus_desktop" / guide).read_bytes(),
                "Embedded guide differs from the source",
            )
    return hashes


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--tag", default="v" + __version__)
    args = p.parse_args()
    for name, digest in verify(args.folder, args.tag).items():
        print(digest, name)
