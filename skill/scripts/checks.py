"""Run 1-4 independent native commands in parallel. No shell expansion or retries.
Usage: python checks.py CMD args ::: CMD args
Static site: python checks.py --preview index.html app.js -- node test.js "{url}"
Only listed assets are served on an ephemeral loopback port for this batch.
Keep ports and outputs separate. Full logs and each exit code are saved in a
fresh project directory. evidence.log lists exits without arguments or output.
The runner exits nonzero if any command fails.
"""
from __future__ import annotations

import codecs
from contextlib import contextmanager, nullcontext
import json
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
        match = re.search(rb"(?im)^[ \t]*(?:FAIL(?:ED)?\b|not ok\b|ERROR\b|AssertionError:|TimeoutError:)", prefix)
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


@contextmanager
def _preview(files: list[str]):
    """Own the listener in this process. No background server, shell or PID lookup."""
    from contextlib import suppress
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from socket import SHUT_RDWR
    from threading import Lock, Thread
    from urllib.parse import unquote

    assets = _preview_assets(files)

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

    with Preview(("127.0.0.1", 0), Handler) as server:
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


def run(args: list[str]) -> int:
    if args in (["-h"], ["--help"]):
        print(__doc__.strip())
        return 0
    preview = nullcontext()
    if args[:1] == ["--preview"]:
        if "--" not in args:
            raise ValueError("Use --preview index.html [assets ...] -- CMD ... \"{url}\"")
        split = args.index("--")
        preview = _preview(args[1:split])
        args = args[split + 1:]
        if "{url}" not in args:
            raise ValueError("Include a separate {url} argument for the preview.")
    jobs = commands(args)
    with preview as port:
        if port:
            url = f"http://127.0.0.1:{port}/"
            jobs = [[url if a == "{url}" else a for a in job] for job in jobs]
        root = Path(tempfile.mkdtemp(prefix=".nexus-captures-", dir=Path.cwd()))
        results = _execute(jobs, root)
    # Explicit attachment only. Exits establish execution, not assertion coverage.
    data = {"dir": root.name, "results": results, "evidence": "evidence.log"}
    with (root / data["evidence"]).open("x", encoding="utf-8", newline="\n") as receipt:
        for job, row in zip(jobs, results):
            tool = Path(job[0]).name.lower().removesuffix(".exe")
            if re.fullmatch(r"python(?:3(?:\.\d+)?)?", tool):
                tool = "python"
            elif tool not in {"node", "pytest", "go", "cargo", "java", "dotnet", "ruby", "deno", "bun"}:
                tool = "native"
            receipt.write(f"{row['log']} {tool} (args omitted), {row['bytes']} bytes, exit={row['exit']}\n")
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
