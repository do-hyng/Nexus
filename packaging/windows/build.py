"""Build x64 MSI and portable ZIP from one unpacked tree. Never install on the build host."""

from __future__ import annotations

import argparse
import hashlib
from importlib.metadata import distribution, version
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import sys
import zipfile

from PySide6.QtCore import QBuffer, QIODevice, QSize
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from nexus_desktop import __version__ as VERSION  # noqa: E402
from nexus_desktop.visuals import ICON_SIZES, brand_icon  # noqa: E402


def icon_file(path):
    icon = brand_icon()
    sizes = ICON_SIZES
    header = struct.pack("<HHH", 0, 1, len(sizes))
    frames = bytearray()
    for n in sizes:
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        # ICO directory entries use physical pixels, even on a scaled build display.
        size = QSize(n, n)
        frame = icon.pixmap(size, 1.0)
        if frame.size() != size or not frame.save(buffer, "PNG"):
            raise RuntimeError("Unable to render app icon")
        data = bytes(buffer.data())
        header += struct.pack(
            "<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(data), 6 + len(sizes) * 16 + len(frames)
        )
        frames.extend(data)
    path.write_bytes(header + frames)


def license_files(root):
    notices = root / "notices"
    shutil.copytree(ROOT / "packaging/notices", notices)
    shutil.copyfile(ROOT / "LICENSE.md", notices / "Nexus.md")
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", notices / "Python.txt")
    pkg = distribution("pyinstaller")
    for entry in pkg.files or []:
        if ".dist-info/licenses/" in str(entry):
            shutil.copyfile(entry.locate(), notices / ("PyInstaller-" + entry.name))
    qt = version("PySide6-Essentials")
    (notices / "Third-party.txt").write_text(
        f"""Nexus v{VERSION} for Windows x64

The Qt Company Ltd. and contributors provide Qt, PySide6 Essentials and Shiboken {qt}.
These unmodified shared libraries are distributed under LGPL v3. See LGPL-3.0-only.txt
and GPL-3.0-only.txt. You may replace them with compatible builds. See Qt-Sources.md.
Python {platform.python_version()} and bundled components: see Python.txt.
PyInstaller {version("PyInstaller")} bootloader: see PyInstaller-COPYING.txt and its exception.
Nexus: see Nexus.md.
""",
        encoding="utf-8",
    )
    for f in (
        "LGPL-3.0-only.txt",
        "GPL-3.0-only.txt",
        "Python.txt",
        "PyInstaller-COPYING.txt",
        "Qt-Sources.md",
    ):
        if not (notices / f).is_file():
            raise RuntimeError(f"Missing notice: {f}")
    return notices


def write_version(root):
    numbers = (*map(int, VERSION.split(".")), 0)
    if len(numbers) != 4 or numbers[0] > 255 or numbers[1] > 255 or numbers[2] > 65535:
        raise ValueError("Invalid MSI version")
    info = root / "version.txt"
    info.write_text(
        f"""VSVersionInfo(
 ffi=FixedFileInfo(filevers={numbers},prodvers={numbers},mask=63,flags=0,OS=262148,fileType=1,subtype=0,date=(0,0)),
 kids=[StringFileInfo([StringTable('040904B0',[
 StringStruct('CompanyName','Nexus'), StringStruct('FileDescription','Nexus'),
 StringStruct('FileVersion','{VERSION}'),StringStruct('InternalName','Nexus'),
 StringStruct('OriginalFilename','Nexus.exe'),StringStruct('ProductName','Nexus'),
 StringStruct('ProductVersion','{VERSION}')])]),VarFileInfo([VarStruct('Translation',[1033,1200])])])""",
        encoding="utf-8",
    )
    return info


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--out", type=Path, required=True, help="New empty output directory")
    root = args.parse_args().out.resolve()
    if os.name != "nt" or struct.calcsize("P") != 8 or sys.flags.optimize:
        raise SystemExit("Use 64-bit Python on Windows without optimization.")
    if not re.fullmatch(r"\d+\.\d+\.\d+", VERSION):
        raise ValueError("Expected a three-part version")
    root.mkdir(parents=True, exist_ok=False)
    os.chdir(ROOT)
    app = QApplication([])
    icon_file(root / "Nexus.ico")
    version_file = write_version(root)
    notices = license_files(root)
    work = root / "freeze"
    public = root / "public"
    public.mkdir()
    os.environ["PYINSTALLER_CONFIG_DIR"] = str(root / "cache")
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "PyInstaller",
            "--log-level",
            "WARN",
            "--windowed",
            "--onedir",
            "--name",
            "Nexus",
            "--noupx",
            "--icon",
            str(root / "Nexus.ico"),
            "--version-file",
            str(version_file),
            "--workpath",
            str(work / "work"),
            "--specpath",
            str(work),
            "--distpath",
            str(work / "dist"),
            "--paths",
            str(ROOT),
            "--add-data",
            str(ROOT / "nexus_desktop/README.ko.md") + ":nexus_desktop",
            "--add-data",
            str(ROOT / "nexus_desktop/README.md") + ":nexus_desktop",
            "--add-data",
            str(notices) + ":notices",
            str(ROOT / "nexus_desktop/__main__.py"),
        ],
        check=True,
    )
    app.quit()
    source = work / "dist/Nexus"
    subprocess.run(
        [sys.executable, "-B", str(Path(__file__).with_name("msi.py")), str(root), VERSION], check=True
    )
    with zipfile.ZipFile(
        public / f"Nexus-v{VERSION}-portable-x64.zip", "w", zipfile.ZIP_DEFLATED
    ) as z:
        for f in sorted(source.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(source.parent).as_posix())
    items = sorted(public.iterdir())
    if len(items) != 2:
        raise ValueError("Unexpected publication set")
    sums = "".join(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n" for f in items)
    (public / "SHA256SUMS.txt").write_text(sums, encoding="ascii", newline="\n")
    print(sums)


if __name__ == "__main__":
    main()
