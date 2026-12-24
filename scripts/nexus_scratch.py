"""Private, process-local scratch space for large Windows test runs."""
from __future__ import annotations

import os
from pathlib import Path
import stat
from contextlib import contextmanager
import tempfile


def scratch_root() -> Path | None:
    if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
        return None
    base = Path(os.environ["LOCALAPPDATA"])
    if not base.is_absolute():
        raise OSError("LOCALAPPDATA must be an absolute path.")
    root = base / "Temp" / "NexusWork"
    root.mkdir(parents=True, exist_ok=True)
    current = root.lstat()
    if current.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or not stat.S_ISDIR(current.st_mode):
        raise OSError("Nexus needs a local, non-linked test scratch directory.")
    flag = stat.FILE_ATTRIBUTE_NOT_CONTENT_INDEXED
    if not current.st_file_attributes & flag:
        import ctypes
        set_attrs = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
        set_attrs.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
        set_attrs.restype = ctypes.c_int
        if not set_attrs(str(root), current.st_file_attributes | flag):
            raise ctypes.WinError(ctypes.get_last_error())
    return root


@contextmanager
def test_temp_dir():
    """Use a fresh directory for the current process and all its test subprocesses."""
    root = scratch_root()
    if root is None:
        yield
        return
    keys = ("TEMP", "TMP", "TMPDIR")
    old = {k: os.environ.get(k) for k in keys}
    original = tempfile.tempdir
    with tempfile.TemporaryDirectory(prefix="t-", dir=root) as folder:
        try:
            for k in keys:
                os.environ[k] = folder
            tempfile.tempdir = folder
            yield
        finally:
            tempfile.tempdir = original
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
