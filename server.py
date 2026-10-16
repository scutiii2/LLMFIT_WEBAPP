"""Local dashboard server for LLMFIT.

Serves index.html and proxies /health and /api/v1/* to a local `llmfit serve`
instance (auto-launching it if it isn't already running), so the browser
only ever talks to one origin and never hits CORS restrictions. Optional
Ollama status and streaming downloads use its local API on port 11434.

Usage:
    python server.py
    (then open http://127.0.0.1:5000)
"""

import atexit
import html
import json
import math
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DASHBOARD_PORT = int(os.environ.get("LLMFIT_DASHBOARD_PORT", "5000"))
LLMFIT_HOST = "127.0.0.1"
LLMFIT_PORT = 8787
LLMFIT_BASE_URL = f"http://{LLMFIT_HOST}:{LLMFIT_PORT}"
OLLAMA_BASE_URL = "http://127.0.0.1:11434"
OLLAMA_PULL_TIMEOUT_SECONDS = 120  # Inactivity timeout, not total download time.
OLLAMA_DECISION_URL = "https://ollama.com/search?c=decision"
OLLAMA_DECISION_TTL_SECONDS = 3600
STARTUP_TIMEOUT_SECONDS = 15

# Approximate Q4_K_M weights plus a fixed runtime allowance, in decimal GB.
BYTES_PER_PARAM = 0.6
OVERHEAD_GB = 1.0
# Inclusive memory/available thresholds; levels match llmfit's HTTP API.
FIT_THRESHOLDS = ((0.6, "Perfect", "perfect"),
                  (0.8, "Good", "good"),
                  (1.0, "Marginal", "marginal"))

INDEX_HTML_PATH = Path(__file__).parent / "index.html"

_spawned_process = None
_decision_cache = {"at": 0.0, "models": None}

_LIST_ITEM_RE = re.compile(r"<li[\s>].*?</li>", re.S)
_LIBRARY_HREF_RE = re.compile(r'href="/library/([^"/?#]+)"')
_DESCRIPTION_RE = re.compile(r'<p [^>]*title="([^"]*)"')
_DOWNLOADS_RE = re.compile(r'title="([\d,]+) downloads"')
_CAPABILITY_RE = re.compile(r'text-indigo-\d+[^>]*>([^<]+)</span>')
_SIZE_RE = re.compile(r'text-blue-\d+[^>]*>([^<]+)</span>')
_CLOUD_RE = re.compile(r'text-cyan-\d+[^>]*>\s*cloud\s*</span>')


def parse_decision_models(page):
    """Extract decision models from the ollama.com search page HTML.

    The site has no public search API, so this reads the listing markup.
    Returns [] when the markup changes and nothing matches.
    """
    models = []
    for item in _LIST_ITEM_RE.findall(page):
        href = _LIBRARY_HREF_RE.search(item)
        if not href:
            continue
        description = _DESCRIPTION_RE.search(item)
        downloads = _DOWNLOADS_RE.search(item)
        models.append({
            "name": href.group(1),
            "description": html.unescape(description.group(1)) if description else "",
            "capabilities": [html.unescape(c).strip() for c in _CAPABILITY_RE.findall(item)],
            "sizes": [html.unescape(z).strip() for z in _SIZE_RE.findall(item)],
            "cloud": bool(_CLOUD_RE.search(item)),
            "downloads": int(downloads.group(1).replace(",", "")) if downloads else None,
        })
    return models


def estimate_fit(size_tag, system):
    """Estimate Q4_K_M fit using GPU VRAM, or available RAM on CPU machines."""
    if not isinstance(size_tag, str) or not isinstance(system, dict):
        return None
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([bm])", size_tag, re.I)
    if not match:
        return None
    params = float(match.group(1)) * (1e9 if match.group(2).lower() == "b" else 1e6)
    available = system.get("gpu_vram_gb" if system.get("has_gpu") else "available_ram_gb")
    if (not math.isfinite(params) or params <= 0
            or not isinstance(available, (int, float))
            or not math.isfinite(available) or available <= 0):
        return None
    memory = params * BYTES_PER_PARAM / 1e9 + OVERHEAD_GB
    ratio = memory / available
    label, level = "Too Tight", "too_tight"
    for threshold, fit_label, fit_level in FIT_THRESHOLDS:
        if ratio <= threshold:
            label, level = fit_label, fit_level
            break
    return {"size": size_tag, "memory_gb": memory, "fit_label": label, "fit_level": level}


def _is_llmfit_healthy():
    try:
        with urllib.request.urlopen(f"{LLMFIT_BASE_URL}/health", timeout=1) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _ensure_llmfit_running():
    global _spawned_process

    print(f"Checking LLMFIT backend API at {LLMFIT_BASE_URL}...")
    if _is_llmfit_healthy():
        print("LLMFIT backend is already running.")
        return

    print("Starting LLMFIT backend...")
    child_env = os.environ.copy()
    if not child_env.get("HOSTNAME", "").strip():
        child_env["HOSTNAME"] = socket.gethostname()
    popen_kwargs = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": child_env,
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
            print("LLMFIT backend is ready.")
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
        elif self.path == "/api/ollama/status":
            self._ollama_status()
        elif self.path == "/api/ollama/decision":
            self._ollama_decision()
        elif self.path.startswith("/api/ollama/"):
            self.send_error(404, "Not found")
        elif self.path == "/health" or self.path.startswith("/api/"):
            self._proxy_to_llmfit()
        else:
            self.send_error(404, "Not found")

    def do_POST(self):
        if self.path != "/api/ollama/pull":
            self.send_error(404, "Not found")
            return
        # A web page on another origin must not initiate local downloads.
        origin = self.headers.get("Origin")
        port = self.server.server_port
        if (origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")) or self.headers.get("Sec-Fetch-Site") == "cross-site":
            self._send_json(403, {"error": "Downloads require the dashboard's origin."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError("Invalid request size")
            payload = json.loads(self.rfile.read(length))
            model = payload.get("model") if isinstance(payload, dict) else None
            if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*(?::[A-Za-z0-9][A-Za-z0-9._-]*)?", model):
                raise ValueError("Invalid Ollama model tag")
        except (ValueError, UnicodeError) as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._ollama_pull(model)

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass

    def _ollama_status(self):
        try:
            with urllib.request.urlopen(f"{OLLAMA_BASE_URL}/api/tags", timeout=3) as resp:
                payload = json.load(resp)
            if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
                raise ValueError("Invalid Ollama model list")
            self._send_json(200, {"connected": True, "models": payload["models"]})
        except (urllib.error.URLError, OSError, ValueError) as exc:
            self._send_json(200, {"connected": False, "models": [],
                                  "error": f"Ollama unavailable at {OLLAMA_BASE_URL}: {exc}"})

    def _ollama_decision(self):
        now = time.monotonic()
        cached = _decision_cache["models"]
        if cached is not None and now - _decision_cache["at"] < OLLAMA_DECISION_TTL_SECONDS:
            self._send_decision_models(cached)
            return
        request = urllib.request.Request(OLLAMA_DECISION_URL, headers={"User-Agent": "llmfit-dashboard"})
        try:
            with urllib.request.urlopen(request, timeout=8) as resp:
                page = resp.read(2_000_000).decode("utf-8", "replace")
            models = parse_decision_models(page)
            if not models:
                raise ValueError("no decision models found; ollama.com page layout may have changed")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            # Serve stale data rather than an empty list when the site is unreachable.
            self._send_decision_models(cached or [], error=f"Could not load ollama.com decision models: {exc}")
            return
        _decision_cache.update(at=now, models=models)
        self._send_decision_models(models)

    def _send_decision_models(self, models, error=None):
        system = None
        try:
            with urllib.request.urlopen(f"{LLMFIT_BASE_URL}/api/v1/system", timeout=3) as resp:
                payload = json.load(resp)
            if isinstance(payload, dict):
                system = payload.get("system")
        except (urllib.error.URLError, OSError, ValueError):
            pass  # Hardware estimates are optional; keep the scraped models usable.
        enriched = []
        for model in models:
            estimates = []
            if not model["cloud"]:
                for size in model["sizes"]:
                    estimate = estimate_fit(size, system)
                    if estimate is not None:
                        estimates.append(estimate)
            enriched.append({**model, "estimates": estimates})
        response = {"models": enriched}
        if error:
            response["error"] = error
        self._send_json(200, response)

    def _ollama_pull(self, model):
        request = urllib.request.Request(
            f"{OLLAMA_BASE_URL}/api/pull",
            data=json.dumps({"model": model, "stream": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            upstream = urllib.request.urlopen(request, timeout=OLLAMA_PULL_TIMEOUT_SECONDS)
        except urllib.error.HTTPError as exc:
            with exc:
                try:
                    payload = json.load(exc)
                    error = payload.get("error", str(exc)) if isinstance(payload, dict) else str(exc)
                except (ValueError, OSError):
                    error = str(exc)
            self._send_json(exc.code, {"error": error})
            return
        except (urllib.error.URLError, OSError) as exc:
            self._send_json(502, {"error": f"Could not reach Ollama: {exc}. Start the Ollama app or run ollama serve."})
            return

        with upstream:
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                # Forward each progress line immediately instead of buffering a download.
                while line := upstream.readline():
                    self.wfile.write(line)
                    self.wfile.flush()
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                pass
            except OSError as exc:
                # Headers are already sent: failures must also be NDJSON.
                try:
                    self.wfile.write(json.dumps({"error": f"Ollama download interrupted: {exc}"}).encode() + b"\n")
                    self.wfile.flush()
                except OSError:
                    pass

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

        if status == 200 and content_type.split(";")[0].strip() == "application/json":
            try:
                payload = json.loads(body)
                node = payload.get("node") if isinstance(payload, dict) else None
                # Existing local llmfit instances may lack HOSTNAME on Windows.
                # Correct the envelope without replacing explicitly named nodes.
                if isinstance(node, dict) and node.get("name") in (None, "", "unknown", "unknown-node"):
                    node["name"] = socket.gethostname()
                    body = json.dumps(payload).encode("utf-8")
            except (ValueError, OSError):
                pass

        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass


def main():
    # The launcher captures stdout through a pipe; show startup lines immediately.
    sys.stdout.reconfigure(line_buffering=True)
    _ensure_llmfit_running()

    server = ThreadingHTTPServer(("127.0.0.1", DASHBOARD_PORT), DashboardHandler)
    print(f"Dashboard ready: http://127.0.0.1:{DASHBOARD_PORT} (open this URL in your browser)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        _stop_spawned_process()


if __name__ == "__main__":
    main()
