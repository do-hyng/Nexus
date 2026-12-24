"""The ICO must be independent of the builder's desktop scaling."""
from pathlib import Path
import os
import struct
import subprocess
import sys
import tempfile
import unittest

from PySide6.QtGui import QImage

ROOT = Path(__file__).resolve().parents[2]


class WindowsArtwork(unittest.TestCase):
    def test_prism_frames_at_fractional_desktop_scale(self):
        # Start a separate Qt instance: changing QT_SCALE_FACTOR after app startup has no effect.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "prism.ico"
            subprocess.run(
                [
                    sys.executable, "-B", "-c",
                    "from pathlib import Path; import runpy, sys; "
                    "from PySide6.QtWidgets import QApplication; app = QApplication([]); "
                    "runpy.run_path('packaging/windows/build.py')['icon_file'](Path(sys.argv[1]))",
                    str(path),
                ],
                cwd=ROOT,
                env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_SCALE_FACTOR": "1.5"},
                timeout=30,
                check=True,
            )
            data = path.read_bytes()
        reserved, category, count = struct.unpack_from("<HHH", data)
        self.assertEqual((reserved, category), (0, 1))
        sizes = set()
        for idx in range(count):
            width, height, _, _, planes, depth, length, start = struct.unpack_from(
                "<BBBBHHII", data, 6 + idx * 16
            )
            n = width or 256
            sizes.add(n)
            self.assertEqual((height or 256, planes, depth), (n, 1, 32))
            image = QImage.fromData(data[start:start+length])
            self.assertEqual((image.width(), image.height()), (n, n))
            self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
            self.assertEqual(image.pixelColor(n // 2, n // 2).name(), "#000000")
            facet = image.pixelColor(n // 2, round(n * .26))
            self.assertTrue(min(facet.red(), facet.green(), facet.blue()) > 210)
        self.assertTrue({16, 24, 32, 48, 64, 128, 256}.issubset(sizes))
