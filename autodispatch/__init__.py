"""Nexus: controller scripts behind the explicitly invoked `$nexus` Codex skill.

The main Codex GPT session is the sole orchestrator.  This package only
executes explicit commands, owns hidden worker processes (Claude Code, agy)
and records state in SQLite.  The internal package name stays `autodispatch`.
"""

__version__ = "0.2.0"
PRODUCT = "nexus"
PROTOCOL = "nexus/1"
SCHEMA_VERSION = 3
