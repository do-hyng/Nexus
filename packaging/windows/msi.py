"""Build a per-user, x64 Windows Installer database from a verified PyInstaller tree."""

import gc
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid
from win32com.client import dynamic as com

root = Path(sys.argv[1]).resolve()
version = sys.argv[2]
source = root / "freeze/dist/Nexus"
public = root / "public"
stage = root / "msi"
stage.mkdir()
os.chdir(stage)
assert (source / "Nexus.exe").is_file()
for guide in ("README.md", "README.ko.md"):
    assert (source / "_internal/nexus_desktop" / guide).is_file(), guide


def guid(name):
    return (
        "{"
        + str(
            uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/do-hyng/Nexus/desktop/windows/" + name)
        ).upper()
        + "}"
    )


product = guid(version + "/perUser")
package = public / f"Nexus-v{version}-Setup.msi"


def short(n, name):
    return f"ND{n:06d}|" + name


dirs = {Path("."): "NexusRoot"}
dir_rows = [
    ("TARGETDIR", None, "SourceDir"),
    ("LocalAppDataFolder", "TARGETDIR", "."),
    ("AppPrograms", "LocalAppDataFolder", "Programs"),
    ("NexusRoot", "AppPrograms", "NXDESK|Nexus Desktop"),
    ("DesktopFolder", "TARGETDIR", "."),
    ("ProgramMenuFolder", "TARGETDIR", "."),
]
nodes = sorted(source.rglob("*"), key=lambda x: x.relative_to(source).as_posix().lower())
assert all(
    p.resolve().is_relative_to(source.resolve()) and not p.is_symlink() and p.name.isascii() for p in nodes
)
for p in nodes:
    if p.is_dir():
        r = p.relative_to(source)
        dirs[r] = f"D{len(dirs):04d}"
        dir_rows.append((dirs[r], dirs[r.parent], short(len(dirs), p.name)))
files = []
comps = {"C_LINKS": "NexusRoot"}
ids = {"C_LINKS": guid("links")}
for p in nodes:
    if not p.is_file():
        continue
    r = p.relative_to(source)
    assert (
        p.suffix.lower() not in (".jsonl", ".pem", ".db", ".lnk", ".ps1", ".bat", ".cmd", ".toml")
        and p.name != "config.json"
    )
    c = "C_" + dirs[r.parent]
    comps[c] = dirs[r.parent]
    ids[c] = guid("dir/" + r.parent.as_posix().casefold())
    fid = "F_MAIN" if r.as_posix() == "Nexus.exe" else f"F{len(files):05d}"
    shutil.copyfile(p, fid)
    files.append((fid, c, p.name))
assert any(f == "F_MAIN" for f, c, name in files)
ddf = [
    ".OPTION EXPLICIT",
    ".Set CabinetNameTemplate=Nexus.cab",
    ".Set DiskDirectoryTemplate=.",
    ".Set MaxDiskSize=0",
    ".Set MaxCabinetSize=0",
    ".Set CompressionType=MSZIP",
    ".Set Cabinet=on",
    ".Set Compress=on",
    ".Set RptFileName=build.rpt",
    ".Set InfFileName=build.inf",
]
Path("files.ddf").write_text("\n".join(ddf + [f for f, c, n in files]) + "\n", encoding="ascii")
proc = subprocess.run(
    [str(Path(os.environ["WINDIR"]) / "System32/makecab.exe"), "/F", "files.ddf"], capture_output=True
)
if proc.returncode or not Path("Nexus.cab").is_file():
    raise RuntimeError(proc.stdout[-450:])
inst = com.Dispatch("WindowsInstaller.Installer")


def disp(obj, attr, op, *args):
    raw = obj._oleobj_
    return raw.Invoke(raw.GetIDsOfNames(attr), 0, op, True, *args)


db = inst.OpenDatabase(str(package), 3)
summary = com.Dispatch(disp(db, "SummaryInformation", 2, 12))
for k, v in {
    2: "Installation Database",
    3: "Nexus v" + version,
    4: "Nexus",
    5: "Installer, Nexus",
    6: "Per-user installation for Windows",
    7: "x64;1033",
    9: "{" + str(uuid.uuid4()).upper() + "}",
    14: 300,
    15: 10,
    18: "Windows Installer",
}.items():
    disp(summary, "Property", 4, k, v)
summary.Persist()


def sql(q, params=None):
    try:
        view = db.OpenView(q)
        if params is None:
            view.Execute()
        else:
            record = inst.CreateRecord(len(params))
            for ix, x in enumerate(params, 1):
                if x is None:
                    continue
                if isinstance(x, Path):
                    record.SetStream(ix, str(x.resolve()))
                else:
                    disp(record, "IntegerData" if isinstance(x, int) else "StringData", 4, ix, x)
            view.Execute(record)
        view.Close()
    except Exception:
        print("Failed to write an MSI table.")
        raise


def add(table, columns, rows):
    sqlcols = ",".join("§" + c + "§" for c in columns).replace("§", chr(96))
    q = f"INSERT INTO §{table}§ ({sqlcols}) VALUES (" + ",".join(["?"] * len(columns)) + ")"
    for row in rows:
        assert len(row) == len(columns)
        sql(q.replace("§", chr(96)), row)


def table(name, definition, primary, rows):
    columns = [x.split()[0] for x in definition.split(",")]
    specs = ",".join("§" + x.split()[0] + "§ " + x.split(" ", 1)[1] for x in definition.split(","))
    index = ",".join("§" + k + "§" for k in primary.split(","))
    sql(f"CREATE TABLE §{name}§ ({specs} PRIMARY KEY {index})".replace("§", chr(96)))
    add(name, columns, rows)


table(
    "Property",
    "Property CHAR(72) NOT NULL,Value CHAR(0) NOT NULL",
    "Property",
    [
        ("ProductCode", product),
        ("ProductName", "Nexus"),
        ("ProductVersion", version),
        ("ProductLanguage", "1033"),
        ("Manufacturer", "Nexus"),
        ("UpgradeCode", guid("perUser")),
        ("SecureCustomProperties", "NEXUSOLDER;NEXUSNEWER"),
        ("ARPPRODUCTICON", "App.ico"),
        ("ARPCOMMENTS", "Nexus - Codex, Claude and Antigravity"),
        ("ARPURLINFOABOUT", "https://github.com/do-hyng/Nexus"),
    ],
)
table(
    "Upgrade",
    "UpgradeCode CHAR(38) NOT NULL,VersionMin CHAR(20),VersionMax CHAR(20),Language CHAR(255),Attributes LONG NOT NULL,Remove CHAR(255),ActionProperty CHAR(72) NOT NULL",
    "UpgradeCode,VersionMin,VersionMax,Language,Attributes",
    [
        (guid("perUser"), None, version, None, 0, None, "NEXUSOLDER"),
        (guid("perUser"), version, None, None, 2, None, "NEXUSNEWER"),
    ],
)
table(
    "LaunchCondition",
    "Condition CHAR(255) NOT NULL,Description CHAR(255) NOT NULL",
    "Condition",
    [("Installed OR NOT NEXUSNEWER", "A newer version of Nexus is already installed.")],
)
table(
    "Directory",
    "Directory CHAR(72) NOT NULL,Directory_Parent CHAR(72),DefaultDir CHAR(255) NOT NULL",
    "Directory",
    dir_rows,
)
table("Icon", "Name CHAR(72) NOT NULL,Data OBJECT NOT NULL", "Name", [("App.ico", root / "Nexus.ico")])
table(
    "Feature",
    "Feature CHAR(38) NOT NULL,Feature_Parent CHAR(38),Title CHAR(64),Description CHAR(255),Display SHORT,Level SHORT NOT NULL,Directory_ CHAR(72),Attributes SHORT NOT NULL",
    "Feature",
    [("Desktop", None, "Nexus", "Local Nexus", 1, 1, "NexusRoot", 0)],
)
table(
    "Component",
    "Component CHAR(72) NOT NULL,ComponentId CHAR(38),Directory_ CHAR(72) NOT NULL,Attributes SHORT NOT NULL,Condition CHAR(255),KeyPath CHAR(72)",
    "Component",
    [(c, ids[c], d, 260, None, "R_" + c) for c, d in comps.items()],
)
table(
    "Registry",
    "Registry CHAR(72) NOT NULL,Root SHORT NOT NULL,Key CHAR(255) NOT NULL,Name CHAR(255),Value CHAR(0),Component_ CHAR(72) NOT NULL",
    "Registry",
    [("R_" + c, 1, r"Software\Nexus Desktop\Components", c, "[ProductVersion]", c) for c in comps],
)
table(
    "FeatureComponents",
    "Feature_ CHAR(38) NOT NULL,Component_ CHAR(72) NOT NULL",
    "Feature_,Component_",
    [("Desktop", c) for c in comps],
)
table(
    "File",
    "File CHAR(72) NOT NULL,Component_ CHAR(72) NOT NULL,FileName CHAR(255) NOT NULL,FileSize LONG NOT NULL,Version CHAR(72),Language CHAR(20),Attributes SHORT,Sequence SHORT NOT NULL",
    "File",
    [
        (
            f,
            c,
            short(n, fname),
            Path(f).stat().st_size,
            (version + ".0" if f == "F_MAIN" else None),
            None,
            512,
            n,
        )
        for n, (f, c, fname) in enumerate(files, 1)
    ],
)
table(
    "Media",
    "DiskId SHORT NOT NULL,LastSequence SHORT NOT NULL,DiskPrompt CHAR(64),Cabinet CHAR(255),VolumeLabel CHAR(32),Source CHAR(72)",
    "DiskId",
    [(1, len(files), None, "#Nexus.cab", None, None)],
)
add("_Streams", ["Name", "Data"], [("Nexus.cab", Path("Nexus.cab"))])
table(
    "Shortcut",
    "Shortcut CHAR(72) NOT NULL,Directory_ CHAR(72) NOT NULL,Name CHAR(128) NOT NULL,Component_ CHAR(72) NOT NULL,Target CHAR(0) NOT NULL,Arguments CHAR(255),Description CHAR(255),Hotkey SHORT,Icon_ CHAR(72),IconIndex SHORT,ShowCmd SHORT,WkDir CHAR(72)",
    "Shortcut",
    [
        (
            "L_" + d,
            d,
            "Nexus",
            "C_LINKS",
            "[#F_MAIN]",
            None,
            "Nexus - Codex, Claude and Antigravity",
            None,
            "App.ico",
            0,
            1,
            "NexusRoot",
        )
        for d in ("DesktopFolder", "ProgramMenuFolder")
    ],
)
table(
    "CustomAction",
    "Action CHAR(72) NOT NULL,Type SHORT NOT NULL,Source CHAR(72),Target CHAR(0)",
    "Action",
    [("SetInstallLocation", 51, "ARPINSTALLLOCATION", "[NexusRoot]")],
)
seq = [
    ("FindRelatedProducts", 25),
    ("LaunchConditions", 100),
    ("CostInitialize", 800),
    ("FileCost", 900),
    ("CostFinalize", 1000),
    ("SetInstallLocation", 1100),
    ("InstallValidate", 1400),
    ("InstallInitialize", 1500),
    ("RemoveExistingProducts", 1550),
    ("ProcessComponents", 1600),
    ("UnpublishFeatures", 1800),
    ("RemoveRegistryValues", 2600),
    ("RemoveShortcuts", 3200),
    ("RemoveFiles", 3500),
    ("RemoveFolders", 3600),
    ("CreateFolders", 3700),
    ("InstallFiles", 4000),
    ("CreateShortcuts", 4500),
    ("WriteRegistryValues", 5000),
    ("RegisterUser", 6000),
    ("RegisterProduct", 6100),
    ("PublishFeatures", 6300),
    ("PublishProduct", 6400),
    ("InstallFinalize", 6600),
]
table(
    "InstallExecuteSequence",
    "Action CHAR(72) NOT NULL,Condition CHAR(255),Sequence SHORT",
    "Action",
    [(n, "NEXUSOLDER" if n == "RemoveExistingProducts" else None, k) for n, k in seq],
)
db.Commit()
# Release the structured storage before computing the sidecar digest.
summary = db = inst = None
gc.collect()
print("Built", package.name, len(files), "files")
