"""Local dashboard server for LLMFIT.

Serves index.html and proxies /health and /api/* to a local `llmfit serve`
instance (auto-launching it if it isn't already running), so the browser
only ever talks to one origin and never hits CORS restrictions.

Usage:
    python server.py
    (then open http://127.0.0.1:5000)
"""

import atexit
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DASHBOARD_PORT = 5000
LLMFIT_HOST = "127.0.0.1"
LLMFIT_PORT = 8787
LLMFIT_BASE_URL = f"http://{LLMFIT_HOST}:{LLMFIT_PORT}"
STARTUP_TIMEOUT_SECONDS = 15

INDEX_HTML_PATH = Path(__file__).parent / "index.html"

_spawned_process = None


def _is_llmfit_healthy():
    try:
        with urllib.request.urlopen(f"{LLMFIT_BASE_URL}/health", timeout=1) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _ensure_llmfit_running():
    global _spawned_process

    if _is_llmfit_healthy():
        print(f"Found llmfit serve already running on {LLMFIT_BASE_URL}")
        return

    print(f"No llmfit serve detected on {LLMFIT_BASE_URL}; launching it now...")
    popen_kwargs = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    try:
        _spawned_process = subprocess.Popen(
            ["llmfit", "serve", "--port", str(LLMFIT_PORT), "--no-dashboard"],
            **popen_kwargs,
        )
    except FileNotFoundError:
        print("ERROR: could not find the 'llmfit' executable on PATH.")
        print("Install llmfit, or start it yourself with:")
        print(f"  llmfit serve --port {LLMFIT_PORT}")
        sys.exit(1)

    atexit.register(_stop_spawned_process)

    deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if _is_llmfit_healthy():
            print("llmfit serve is up.")
            return
        time.sleep(0.3)

    print(f"ERROR: llmfit serve did not become healthy within {STARTUP_TIMEOUT_SECONDS}s.")
    sys.exit(1)


def _stop_spawned_process():
    if _spawned_process is not None and _spawned_process.poll() is None:
        _spawned_process.terminate()


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        if self.path == "/" or self.path == "":
            self._serve_index()
        elif self.path == "/health" or self.path.startswith("/api/"):
            self._proxy_to_llmfit()
        else:
            self.send_error(404, "Not found")

    def _serve_index(self):
        try:
            body = INDEX_HTML_PATH.read_bytes()
        except OSError:
            self.send_error(500, "index.html not found")
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass

    def _proxy_to_llmfit(self):
        upstream_url = f"{LLMFIT_BASE_URL}{self.path}"
        try:
            with urllib.request.urlopen(upstream_url, timeout=5) as resp:
                body = resp.read()
                status = resp.status
                content_type = resp.headers.get("Content-Type", "application/json")
        except urllib.error.HTTPError as e:
            body = e.read()
            status = e.code
            content_type = e.headers.get("Content-Type", "application/json")
        except (urllib.error.URLError, OSError) as e:
            body = json.dumps(
                {"error": f"Could not reach llmfit serve at {LLMFIT_BASE_URL}: {e}"}
            ).encode("utf-8")
            status = 502
            content_type = "application/json"

        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass


def main():
    _ensure_llmfit_running()

    server = ThreadingHTTPServer(("127.0.0.1", DASHBOARD_PORT), DashboardHandler)
    print(f"Dashboard running at http://127.0.0.1:{DASHBOARD_PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        _stop_spawned_process()


if __name__ == "__main__":
    main()
