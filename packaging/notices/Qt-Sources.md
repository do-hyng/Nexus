# Third-party components

Qt, PySide6 Essentials and Shiboken 6.11.0 are distributed as unmodified, dynamically linked libraries. Copyright The Qt Company Ltd. and contributors. The Windows package contains the [LGPL v3](LGPL-3.0-only.txt) and [GPL v3](GPL-3.0-only.txt) license texts.

- [Corresponding Qt 6.11.0 source](https://download.qt.io/archive/qt/6.11/6.11.0/single/qt-everywhere-src-6.11.0.tar.xz) includes the build scripts and third-party attributions.
- [PySide and Shiboken 6.11.0 source](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.11.0-src/pyside-setup-everywhere-src-6.11.0.tar.xz) and [tag](https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v6.11.0).
- You can build compatible replacements and substitute the shared libraries under the extracted application's _internal/PySide6 and _internal/shiboken6 directories. Keep their filenames and architecture. The portable build works without reinstalling.
- [Python](https://www.python.org/), its bundled components and the [PyInstaller bootloader](https://pyinstaller.org/en/stable/license.html) retain their original licenses. The Windows package includes the Python license and PyInstaller exception in _internal/notices.

<details>
<summary>한국어</summary>

Windows 배포판은 Qt, PySide6 Essentials, Shiboken 6.11.0의 공유 라이브러리를 수정하지 않고 사용합니다. 위 링크에서 해당 소스와 라이선스를 확인할 수 있습니다. 호환되는 빌드를 같은 파일명으로 교체할 수 있습니다. Python과 PyInstaller의 라이선스 파일도 배포판에 포함합니다.

</details>
