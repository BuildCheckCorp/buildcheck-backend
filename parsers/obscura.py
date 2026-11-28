"""Obscura started by the parser itself for the duration of one run.

    server = ObscuraServer("obscura")
    cdp_url = server.start()   # obscura serve --stealth on a free local port
    ...                        # Playwright: chromium.connect_over_cdp(cdp_url)
    server.stop()

The image ships the binary (Dockerfile, INSTALL_OBSCURA); locally it is
`.obscura/obscura.exe` (PARSER_OBSCURA_PATH). The server listens on 127.0.0.1 only and
keeps its cookies / storage in a temporary directory removed on stop().
"""

from __future__ import annotations

import json
import logging
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("parsers.obscura")

STARTUP_TIMEOUT_SECONDS = 30.0
STOP_TIMEOUT_SECONDS = 10.0


class ObscuraError(Exception):
    """Obscura could not be found or did not start."""


def find_binary(path: str) -> str | None:
    """Full path of the executable (a bare name is looked up in PATH); None if absent."""
    if not path:
        return None
    if Path(path).is_file():
        return str(Path(path).resolve())
    return shutil.which(path)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def cdp_version(http_url: str, timeout: float = 2.0) -> str | None:
    """Browser version from /json/version, or None while the server is not answering."""
    try:
        with urllib.request.urlopen(f"{http_url}/json/version", timeout=timeout) as resp:
            return json.load(resp).get("Browser") or "?"
    except (OSError, ValueError):
        return None


class ObscuraServer:
    def __init__(
        self,
        binary: str,
        user_agent: str | None = None,
        startup_timeout: float = STARTUP_TIMEOUT_SECONDS,
    ) -> None:
        self.binary = binary
        self.user_agent = user_agent
        self.startup_timeout = startup_timeout
        self.url: str | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._tmp: tempfile.TemporaryDirectory[str] | None = None
        self._log_file = None

    def start(self) -> str:
        """Launch `obscura serve --stealth`, wait until CDP answers, return its http:// URL."""
        exe = find_binary(self.binary)
        if exe is None:
            raise ObscuraError(f"Obscura не найдена ({self.binary!r})")
        self._tmp = tempfile.TemporaryDirectory(prefix="obscura-", ignore_cleanup_errors=True)
        tmp = Path(self._tmp.name)
        port = _free_port()
        cmd = [
            exe, "serve", "--stealth",
            "--host", "127.0.0.1", "--port", str(port),
            "--storage-dir", str(tmp / "storage"),
        ]
        if self.user_agent:
            cmd += ["--user-agent", self.user_agent]
        self._log_file = open(tmp / "obscura.log", "wb")  # noqa: SIM115 - closed in stop()
        self._proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            cmd, stdin=subprocess.DEVNULL, stdout=self._log_file, stderr=subprocess.STDOUT
        )
        url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            code = self._proc.poll()
            if code is not None:
                tail = self._log_tail()
                self.stop()
                raise ObscuraError(f"Obscura завершилась при запуске (код {code}): {tail}")
            version = cdp_version(url, timeout=1.0)
            if version:
                self.url = url
                log.info("Obscura started: %s (%s, pid %d)", url, version, self._proc.pid)
                return url
            time.sleep(0.2)
        tail = self._log_tail()
        self.stop()
        raise ObscuraError(f"Obscura не ответила за {self.startup_timeout:.0f} с: {tail}")

    def _log_tail(self, limit: int = 500) -> str:
        if self._tmp is None:
            return ""
        try:
            self._log_file.flush()
            data = (Path(self._tmp.name) / "obscura.log").read_bytes()
        except (OSError, AttributeError):
            return ""
        return data[-limit:].decode("utf-8", "replace").strip()

    def stop(self) -> None:
        """Stop the process started by start() (it is ours: nothing else is touched)."""
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=STOP_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=STOP_TIMEOUT_SECONDS)
            log.info("Obscura stopped (pid %d)", proc.pid)
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None
        self.url = None
