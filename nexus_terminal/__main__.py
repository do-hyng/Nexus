"""``python -m nexus_terminal`` 또는 ``python <이 폴더>`` 로 실행한다."""
import os
import sys

if sys.version_info < (3, 10):
    sys.stderr.write("Python 3.10 or newer is required.\n")
    sys.exit(1)

if not __package__:
    # Started as a directory (nexus-terminal.cmd). Import only from the folder
    # that holds this package, never from the user's project folder.
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [os.path.dirname(_here)] + [
        p for p in sys.path if p and os.path.abspath(p) != _here]

from nexus_terminal.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
