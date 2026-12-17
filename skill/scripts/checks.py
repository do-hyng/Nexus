"""Run 1-4 parallel commands. No shell or retries.
python checks.py CMD args ::: CMD args
[--compare DIR] --inputs FILE ... -- CMD ... (or --preview ... -- CMD ...)
--compare checks declared inputs, logs, commands and selected environment only. No execution. Rerun if unsure.
python checks.py --get PORT [ASSET ...] (index.html + assets, 0=free)
python checks.py --preview index.html app.js -- node test.js "{url}"
List public assets only. Separate outputs. Local logs and exit codes.
evidence.log lists exits without args or output. Any failure returns nonzero.
"""
from __future__ import annotations

import codecs
from contextlib import closing, contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


def commands(args: list[str]) -> list[list[str]]:
    groups: list[list[str]] = [[]]
    for arg in args:
        if arg == ":::":
            groups.append([])
        else:
            groups[-1].append(arg)
    if len(groups) > 4 or not all(groups):
        raise ValueError("Use 1–4 independent commands separated by :::")
    # Validate the entire request before launching anything. No shell expansion,
    # discovery of project scripts, command files, or automatic retries.
    for index, group in enumerate(groups, 1):
        exe = shutil.which(group[0])
        # On Windows a bare name may resolve in the current project before PATH.
        if (not exe or Path(exe).suffix.lower() in (".bat", ".cmd")
                or (Path(group[0]).name == group[0] and Path(exe).absolute().parent == Path.cwd())):
            raise ValueError(f"Expected a native executable at position {index}.")
        group[0] = str(Path(exe).absolute())
    return groups


def _summary(log, code: int) -> dict:
    """Share the existing preview budget between the first diagnostic and the tail."""
    size = log.seek(0, 2)
    row = {"exit": code, "bytes": size}
    budget = 480
    if code and size > budget:
        log.seek(0)
        prefix = log.read(min(size, 65536))
        # Keep the head of stack traces that would otherwise disappear from the preview.
        failure = (
            rb"(?im)^[ \t]*(?:\x1b\[[0-9;]*m)*(?:FAIL(?:ED)?\b|not ok\b|ERROR\b|"
            rb"(?:[\w.]+:[ \t]+)?(?:\w*Error(?: \[\w+\])?:|Timeout \d+(?:\.\d+)?ms exceeded\b))"
        )
        match = re.search(failure, prefix)
        if match and match.start() < size - budget:
            first = b"\n".join(prefix[match.start():match.start()+240].splitlines()[:3])
            # A bounded prefix may end inside a code point. Keep errors within it visible.
            row["first_failure"] = codecs.utf_8_decode(first, "replace", False)[0].strip()
            budget -= len(first)
    log.seek(max(0, size - budget))
    tail = log.read(budget)
    if size > budget:
        # Only a cut may expose leading continuation bytes (up to three in UTF-8).
        tail = re.sub(rb"^[\x80-\xbf]{1,3}", b"", tail)
    row["tail"] = tail.decode("utf-8", "replace").strip()
    return row


def _preview_assets(files: list[str]) -> dict[str, tuple[str, bytes]]:
    """Freeze only explicitly named public assets before launching any checks."""
    types = {"html": "text/html", "css": "text/css", "js": "text/javascript", "mjs": "text/javascript",
             "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp",
             "svg": "image/svg+xml", "woff2": "font/woff2", "ico": "image/x-icon"}
    assets = {}
    root = Path.cwd()
    for name in files:
        path = Path(name)
        media = types.get(path.suffix[1:].lower())
        if (not media or path.anchor or any(p.startswith(".") for p in path.parts)
                or re.search(r"[:?#\x00-\x1f]", name)
                or path.resolve(strict=True) != root / path or not path.is_file()):
            raise ValueError("Expected explicit static assets inside the project.")
        key = "/" + path.as_posix()
        if key not in assets:
            assets[key] = media, path.read_bytes()
    if "/index.html" not in assets or not assets["/index.html"][1]:
        raise ValueError("Include a nonempty index.html in --preview.")
    assets["/"] = assets["/index.html"]
    return assets


def _preview(files: list[str], port: int = 0):
    return _serve(_preview_assets(files), port)


@contextmanager
def _serve(assets: dict[str, tuple[str, bytes]], port: int):
    """Own the listener in this process. No background server, shell or PID lookup."""
    from contextlib import suppress
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from socket import SHUT_RDWR
    from threading import Lock, Thread
    from urllib.parse import unquote

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *args):
            pass

        def handle(self):
            with suppress(ConnectionError):  # Clients may abandon pending image requests.
                super().handle()

        def do_GET(self):
            asset = assets.get(unquote(self.path.partition("?")[0]))
            if not asset or self.headers.get("Host") != host:
                self.send_error(404)
                return
            media, body = asset
            self.send_response(200)
            self.send_header("Content-Type", media + ("; charset=utf-8" if media.startswith("text/") else ""))
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command == "GET":
                self.wfile.write(body)

        do_HEAD = do_GET

    clients = set()
    guard = Lock()

    class Preview(ThreadingHTTPServer):
        allow_reuse_address = os.name != "nt"  # Never share an occupied Windows port.
        allow_reuse_port = False
        request_queue_size = 32  # Allow each of four clients a burst of static asset requests.
        daemon_threads = False  # Join request handlers when the listener closes.

        def get_request(self):
            client, address = super().get_request()
            with guard:
                clients.add(client)
            return client, address

        def shutdown_request(self, request):
            with guard:
                clients.discard(request)
            super().shutdown_request(request)

    with Preview(("127.0.0.1", port), Handler) as server:
        host = f"127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()
            # Wake idle browser preconnects before waiting for handlers.
            with guard:
                for client in clients:
                    with suppress(OSError):
                        client.shutdown(SHUT_RDWR)


def _get(args: list[str]) -> int:
    from http.client import HTTPConnection, HTTPException

    from urllib.parse import quote

    if not args or not re.fullmatch(r"0|[1-9][0-9]{3,4}", args[0]) or not (
            args[0] == "0" or 1024 <= int(args[0]) <= 65535):
        raise ValueError("Use --get 0 or a port in 1024–65535.")
    assets = _preview_assets(["index.html", *args[1:]])
    with _serve(assets, int(args[0])) as port:
        try:
            for path, (_, body) in assets.items():
                if path == "/":
                    continue
                with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as client:
                    client.request("GET", "/" if path == "/index.html" else quote(path))
                    with client.getresponse() as response:
                        if (response.status != 200 or response.getheader("Content-Length") != str(len(body))
                                or response.read() != body):
                            raise ValueError("Invalid HTTP preview.")
        except HTTPException as error:
            raise ValueError("HTTP preview failed.") from error
    result = {"http": 200, "bytes": len(assets["/"][1]), "preview": {"port": port, "closed": True}}
    if len(assets) > 2:
        result["assets"] = len(assets) - 2
    print(json.dumps(result))
    return 0


def _execute(jobs: list[list[str]], root: Path) -> list[dict]:
    processes = []
    logs = []
    try:
        for number, job in enumerate(jobs, 1):
            log = (root / f"{number}.log").open("x+b")
            logs.append(log)
            processes.append(subprocess.Popen(
                job, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ))
        codes = [process.wait() for process in processes]
        # Read the same open handles. Keep full, separate byte streams on disk.
        results = []
        for number, (code, log) in enumerate(zip(codes, logs), 1):
            results.append({"log": f"{number}.log", **_summary(log, code)})
        return results
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait()
        for log in logs:
            log.close()


def _digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(131072), b""):
            value.update(chunk)
    return value.hexdigest()


def _fingerprint(inputs: list[str], jobs: list[list[str]], assets: list[str]) -> str:
    """Fingerprint declared conditions only. Never persist arguments or environment values."""
    root = Path.cwd()
    names = sorted(set(inputs + assets))
    context = {k: os.environ.get(k) for k in ("LANG", "LC_ALL", "TZ", "PYTHONPATH", "NODE_PATH",
               "NODE_OPTIONS", "NODE_ENV", "PLAYWRIGHT_MODULE_PATH", "CI", "PATH")}
    programs = {}
    for job in jobs:
        info = Path(job[0]).stat()
        programs[job[0]] = (info.st_size, info.st_mtime_ns, info.st_ino)
    remaining = 32 * 1024 * 1024
    sources = {}
    for name in names:
        path = Path(name)
        parts = path.parts
        if parts and re.fullmatch(r"\.nexus-captures-[A-Za-z0-9_-]{1,96}", parts[0]):
            parts = parts[1:]
        if (path.anchor or any(part.startswith(".") for part in parts) or ":" in name
                or path.name.lower().startswith(("id_rsa", "id_ed25519"))
                or path.name.lower() in {"secrets.json", "credentials.json"}
                or path.suffix.lower() in {".pem", ".key", ".pfx"}
                or path.resolve(strict=True) != root / path or not path.is_file()):
            raise ValueError("Use explicit, ordinary project inputs.")
        remaining -= path.stat().st_size
        if remaining < 0:
            raise ValueError("Inputs exceed 32 MiB.")
        sources[name] = _digest(path)
    identity = [1, str(root), sys.platform, sys.version, context, programs, jobs, assets, sources]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def _matches(folder: str, fingerprint: str, count: int) -> bool:
    """Compare a local run for manual review. Never execute a command or certify missing inputs."""
    folder = str(Path(folder))
    if not re.fullmatch(r"\.nexus-captures-[a-z0-9_-]{1,96}", folder):
        raise ValueError("Expected a local checks directory.")
    root = Path.cwd() / folder
    file = root / "results.json"
    if file.resolve(strict=True) != file or not file.is_file() or file.stat().st_size > 65536:
        raise ValueError("Invalid result receipt.")
    data = json.loads(file.read_bytes())
    if (not isinstance(data, dict) or data.get("fingerprint") != fingerprint or data.get("dir") != folder
            or data.get("inputs_stable") is not True):
        return False
    evidence = root / "evidence.log"
    if (not evidence.is_file() or evidence.resolve() != evidence
            or data.get("exits_sha256") != _digest(evidence)):
        return False
    rows = data.get("results")
    if not isinstance(rows, list) or len(rows) != count:
        return False
    for n, row in enumerate(rows, 1):
        log = root / f"{n}.log"
        if (not isinstance(row, dict) or type(row.get("exit")) is not int or row["exit"] != 0
                or row.get("log") != log.name or not log.is_file() or log.resolve() != log
                or row.get("sha256") != _digest(log)):
            return False
    return True


def run(args: list[str]) -> int:
    if args in (["-h"], ["--help"]):
        print(__doc__.strip())
        return 0
    if args[:1] == ["--get"]:
        return _get(args[1:])
    compare = None
    if args[:1] == ["--compare"]:
        if len(args) < 3 or args[2] != "--inputs":
            raise ValueError("--compare DIR requires the original --inputs and command.")
        compare, args = args[1], args[2:]
    inputs = []
    if args[:1] == ["--inputs"]:
        if "--" not in args or args.index("--") < 2:
            raise ValueError("Use --inputs FILE ... -- CMD ...")
        end = args.index("--")
        inputs, args = args[1:end], args[end + 1:]
    preview = nullcontext()
    assets = []
    if args[:1] == ["--preview"]:
        if "--" not in args:
            raise ValueError("Use --preview index.html [assets ...] -- CMD ... \"{url}\"")
        split = args.index("--")
        assets = args[1:split]
        preview = _preview(assets)
        args = args[split + 1:]
        if "{url}" not in args:
            raise ValueError("Include a separate {url} argument for the preview.")
    jobs = commands(args)
    fingerprint = _fingerprint(inputs, jobs, assets) if inputs else None
    if compare is not None:
        matches = _matches(compare, fingerprint, len(jobs))
        print(json.dumps({"matches": matches, "ran": False}))
        return int(not matches)
    with preview as port:
        live = jobs
        if port:
            url = f"http://127.0.0.1:{port}/"
            live = [[url if a == "{url}" else a for a in job] for job in jobs]
        root = Path(tempfile.mkdtemp(prefix=".nexus-captures-", dir=Path.cwd()))
        results = _execute(live, root)
    # Explicit attachment only. Exits establish execution, not assertion coverage.
    data = {"dir": root.name, "results": results, "evidence": "evidence.log"}
    if fingerprint:
        try:
            stable = _fingerprint(inputs, jobs, assets) == fingerprint
        except (ValueError, OSError):
            stable = False
        data.update(fingerprint=fingerprint, inputs_stable=stable)
        for row in results:
            row["sha256"] = _digest(root / row["log"])
    with (root / data["evidence"]).open("x", encoding="utf-8", newline="\n") as receipt:
        for job, row in zip(jobs, results):
            tool = Path(job[0]).name.lower().removesuffix(".exe")
            if re.fullmatch(r"python(?:3(?:\.\d+)?)?", tool):
                tool = "python"
            elif tool not in {"node", "pytest", "go", "cargo", "java", "dotnet", "ruby", "deno", "bun"}:
                tool = "native"
            receipt.write(f"{row['log']} {tool} (args omitted), {row['bytes']} bytes, exit={row['exit']}\n")
    if fingerprint:
        data["exits_sha256"] = _digest(root / data["evidence"])
    if port:
        data["preview"] = {"port": port, "closed": True}
    summary = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    with (root / "results.json").open("xb") as report:
        report.write(summary)
    sys.stdout.buffer.write(summary)
    return int(any(row["exit"] for row in results))


if __name__ == "__main__":
    try:
        sys.exit(run(sys.argv[1:]))
    except (ValueError, OSError) as error:
        sys.exit(f"checks: {error}")
