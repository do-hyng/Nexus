"""Entry point used by the cmd launcher and by worker-side MCP servers.

Running a file (instead of ``-m``) keeps sys.path pinned to this directory so the
installed copy never imports a different ``autodispatch`` package.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from autodispatch.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
