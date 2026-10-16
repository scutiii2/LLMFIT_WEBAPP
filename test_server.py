"""HTTP integration tests; Ollama is a local fixture, no models are downloaded."""

import http.client
import io
import json
import os
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
import urllib.error

import server


class UpstreamHandler(BaseHTTPRequestHandler):
    mode = "normal"
    node_name = "fixture-node"
    release = threading.Event()
    final_sent = threading.Event()
    received = None

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/api/tags":
            data = {"models": [{"name": "qwen2.5:7b", "model": "qwen2.5:7b",
                                "size": 4683075271, "digest": "fixture",
                                "modified_at": "2026-10-14T00:00:00Z",
                                "details": {"format": "gguf", "family": "qwen2",
                                            "families": ["qwen2"], "parameter_size": "7.6B",
                                            "quantization_level": "Q4_K_M"}}]}
        else:
            data = {"node": {"name": self.node_name, "os": "windows"},
                    "models": [{"name": "catalog-model", "installed": True}]}
        body = b"not json" if self.mode == "malformed" else json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        type(self).received = (self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        if self.mode == "http_error":
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b'{"error":"model not found"}')
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        self.wfile.write(b'{"status":"pulling layer","digest":"sha256:one","total":100,"completed":25}\n')
        self.wfile.flush()
        if self.mode == "delayed":
            self.release.wait(3)
        final = b'{"error":"disk full"}\n' if self.mode == "stream_error" else b'{"status":"success"}\n'
        self.final_sent.set()
        self.wfile.write(final)


class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
        cls.dashboard = ThreadingHTTPServer(("127.0.0.1", 0), server.DashboardHandler)
        for http_server in (cls.upstream, cls.dashboard):
            threading.Thread(target=http_server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{cls.upstream.server_port}"
        cls.settings = patch.multiple(server, OLLAMA_BASE_URL=base, LLMFIT_BASE_URL=base, create=True)
        cls.settings.start()

    @classmethod
    def tearDownClass(cls):
        cls.settings.stop()
        for http_server in (cls.dashboard, cls.upstream):
            http_server.shutdown()
            http_server.server_close()

    def setUp(self):
        UpstreamHandler.mode = "normal"
        UpstreamHandler.node_name = "fixture-node"
        UpstreamHandler.received = None
        UpstreamHandler.release.clear()
        UpstreamHandler.final_sent.clear()
        self.connection = http.client.HTTPConnection("127.0.0.1", self.dashboard.server_port, timeout=5)
        self.addCleanup(self.connection.close)

    def request(self, method, path, body=None, headers=None):
        self.connection.request(method, path, body, headers or {})
        response = self.connection.getresponse()
        self.addCleanup(response.close)
        return response

    def decision_request(self, system=None, error=None, cache=None):
        models = cache if cache is not None else [{
            "name": "local", "description": "Decision model", "capabilities": ["decision"],
            "sizes": ["9b", "0.8b", "junk"], "cloud": False, "downloads": 12,
        }, {
            "name": "cloud", "description": "Cloud model", "capabilities": ["decision"],
            "sizes": ["9b"], "cloud": True, "downloads": 10,
        }]
        with patch.dict(server._decision_cache, {"at": server.time.monotonic(), "models": models}), \
             patch("server.urllib.request.urlopen", side_effect=error,
                   return_value=io.BytesIO(json.dumps({"system": system}).encode())):
            response = self.request("GET", "/api/ollama/decision")
            self.assertEqual(response.status, 200)
            return json.loads(response.read())

    def test_decision_estimates_for_local_sizes_but_not_cloud(self):
        payload = self.decision_request({"has_gpu": True, "gpu_vram_gb": 8,
                                         "available_ram_gb": 1, "total_ram_gb": 16})
        self.assertEqual(payload["models"][0]["estimates"], [
            {"size": "9b", "memory_gb": 6.4, "fit_label": "Good", "fit_level": "good"},
            {"size": "0.8b", "memory_gb": 1.48, "fit_label": "Perfect", "fit_level": "perfect"},
        ])
        self.assertEqual(payload["models"][1]["estimates"], [])

    def test_decision_system_failure_still_returns_models(self):
        payload = self.decision_request(error=urllib.error.URLError("offline"))
        self.assertEqual([m["name"] for m in payload["models"]], ["local", "cloud"])
        self.assertTrue(all(m["estimates"] == [] for m in payload["models"]))

    def test_decision_recomputes_estimates_without_mutating_cache(self):
        cached = [{"name": "local", "sizes": ["9b"], "cloud": False}]
        first = self.decision_request({"has_gpu": True, "gpu_vram_gb": 8}, cache=cached)
        second = self.decision_request({"has_gpu": True, "gpu_vram_gb": 4}, cache=cached)
        self.assertEqual(first["models"][0]["estimates"][0]["fit_label"], "Good")
        self.assertEqual(second["models"][0]["estimates"][0]["fit_label"], "Too Tight")
        self.assertNotIn("estimates", cached[0])

    def test_decision_fresh_scrape_adds_estimates_only_to_response(self):
        page = DecisionParserTests.PAGE.replace('text-cyan-500', 'text-gray-500')
        with patch.dict(server._decision_cache, {"at": 0, "models": None}), \
             patch("server.urllib.request.urlopen", side_effect=[
                 io.BytesIO(page.encode()),
                 io.BytesIO(b'{"system":{"has_gpu":false,"available_ram_gb":8}}'),
             ]):
            response = self.request("GET", "/api/ollama/decision")
            self.assertEqual(response.status, 200)
            model = json.loads(response.read())["models"][0]
            self.assertEqual(model["estimates"][0]["fit_label"], "Good")
            self.assertNotIn("estimates", server._decision_cache["models"][0])

    def test_decision_stale_scrape_still_gets_current_estimates(self):
        cached = [{"name": "stale", "sizes": ["9b"], "cloud": False}]
        with patch.dict(server._decision_cache, {"at": 0, "models": cached}), \
             patch("server.urllib.request.urlopen", side_effect=[
                 urllib.error.URLError("site offline"),
                 io.BytesIO(b'{"system":{"has_gpu":true,"gpu_vram_gb":8}}'),
             ]):
            response = self.request("GET", "/api/ollama/decision")
            self.assertEqual(response.status, 200)
            payload = json.loads(response.read())
            self.assertIn("site offline", payload["error"])
            self.assertEqual(payload["models"][0]["estimates"][0]["fit_label"], "Good")
            self.assertNotIn("estimates", cached[0])

    def test_decision_missing_system_and_unknown_sizes_give_no_estimates(self):
        payload = self.decision_request(None)
        self.assertTrue(all(m["estimates"] == [] for m in payload["models"]))
        for sizes in ([], ["unknown"]):
            with self.subTest(sizes=sizes):
                payload = self.decision_request({"available_ram_gb": 8}, cache=[
                    {"name": "unknown", "sizes": sizes, "cloud": False}])
                self.assertEqual(payload["models"][0]["estimates"], [])

    def test_status_reports_actual_ollama_models_and_quantization(self):
        response = self.request("GET", "/api/ollama/status")
        self.assertEqual(response.status, 200)
        payload = json.loads(response.read())
        self.assertTrue(payload["connected"])
        self.assertEqual(payload["models"][0]["name"], "qwen2.5:7b")
        self.assertEqual(payload["models"][0]["details"]["quantization_level"], "Q4_K_M")

    def test_unknown_node_from_existing_llmfit_uses_windows_hostname(self):
        UpstreamHandler.node_name = "unknown-node"
        with patch("socket.gethostname", return_value="Windows-PC"):
            for path in ("/health", "/api/v1/system", "/api/v1/models?limit=200"):
                with self.subTest(path=path):
                    response = self.request("GET", path)
                    payload = json.loads(response.read())
                    self.assertEqual(payload["node"], {"name": "Windows-PC", "os": "windows"})
                    self.assertEqual(payload["models"][0]["name"], "catalog-model")

    def test_configured_node_name_is_preserved(self):
        UpstreamHandler.node_name = "custom-node"
        response = self.request("GET", "/api/v1/system")
        self.assertEqual(json.loads(response.read())["node"]["name"], "custom-node")

    def test_offline_ollama_is_independent_of_llmfit(self):
        with patch("server.urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            response = self.request("GET", "/api/ollama/status")
            self.assertEqual(response.status, 200)
            payload = json.loads(response.read())
        self.assertFalse(payload["connected"])
        self.assertEqual(payload["models"], [])
        response = self.request("GET", "/api/v1/models?limit=200")
        self.assertEqual(json.loads(response.read())["models"][0]["name"], "catalog-model")

    def test_malformed_ollama_status_is_reported_as_unavailable(self):
        UpstreamHandler.mode = "malformed"
        response = self.request("GET", "/api/ollama/status")
        self.assertEqual(response.status, 200)
        self.assertFalse(json.loads(response.read())["connected"])

    def test_pull_forwards_tag_and_streams_before_download_finishes(self):
        UpstreamHandler.mode = "delayed"
        response = self.request("POST", "/api/ollama/pull", '{"model":"qwen2.5:7b"}')
        try:
            self.assertEqual(response.status, 200)
            self.assertIn("application/x-ndjson", response.getheader("Content-Type"))
            self.assertEqual(json.loads(response.readline())["completed"], 25)
            self.assertFalse(UpstreamHandler.final_sent.is_set())
        finally:
            UpstreamHandler.release.set()
        self.assertEqual(json.loads(response.readline())["status"], "success")
        self.assertEqual(UpstreamHandler.received, ("/api/pull", {"model": "qwen2.5:7b", "stream": True}))

    def test_pull_preserves_http_error(self):
        UpstreamHandler.mode = "http_error"
        response = self.request("POST", "/api/ollama/pull", '{"model":"missing:7b"}')
        self.assertEqual(response.status, 404)
        self.assertEqual(json.loads(response.read())["error"], "model not found")

    def test_pull_preserves_stream_error(self):
        UpstreamHandler.mode = "stream_error"
        response = self.request("POST", "/api/ollama/pull", '{"model":"qwen2.5:7b"}')
        self.assertEqual(response.status, 200)
        lines = response.read().splitlines()
        self.assertEqual(json.loads(lines[-1])["error"], "disk full")

    def test_bad_pull_requests_never_reach_ollama(self):
        for body in ('not json', '[]', '{}', '{"model":""}', '{"model":"https://example.com/model"}'):
            with self.subTest(body=body):
                response = self.request("POST", "/api/ollama/pull", body)
                self.assertEqual(response.status, 400)
                response.read()
                self.assertIsNone(UpstreamHandler.received)

    def test_cross_origin_pull_is_rejected(self):
        response = self.request("POST", "/api/ollama/pull", '{"model":"qwen2.5:7b"}',
                                {"Origin": "https://another-site.example"})
        self.assertEqual(response.status, 403)
        response.read()
        self.assertIsNone(UpstreamHandler.received)

    def test_unknown_ollama_endpoint_is_not_forwarded_to_llmfit(self):
        response = self.request("GET", "/api/ollama/unknown")
        self.assertEqual(response.status, 404)
        response.read()


class StartupTests(unittest.TestCase):
    def test_dashboard_uses_port_selected_by_launcher(self):
        result = subprocess.run(
            [sys.executable, "-c", "import server; print(server.DASHBOARD_PORT)"],
            env={**os.environ, "LLMFIT_DASHBOARD_PORT": "5099"},
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(result.stdout.strip(), "5099")

    def check_spawn_environment(self, hostname):
        captured = {}

        def start_process(args, **kwargs):
            captured.update(kwargs.get("env", {}))
            return object()

        with patch.dict(os.environ, {"HOSTNAME": hostname}), \
             patch("socket.gethostname", return_value="Windows-PC"), \
             patch.object(server, "_spawned_process", None), \
             patch.object(server, "_is_llmfit_healthy", side_effect=[False, True]), \
             patch("server.subprocess.Popen", side_effect=start_process), \
             patch("server.atexit.register"):
            server._ensure_llmfit_running()
        return captured

    def test_new_llmfit_receives_hostname_when_variable_is_empty(self):
        self.assertEqual(self.check_spawn_environment("").get("HOSTNAME"), "Windows-PC")

    def test_new_llmfit_preserves_explicit_hostname(self):
        self.assertEqual(self.check_spawn_environment("chosen-node").get("HOSTNAME"), "chosen-node")


if __name__ == "__main__":
    unittest.main()


class DecisionParserTests(unittest.TestCase):
    PAGE = '''<ul><li class="x"><a href="/library/nimble"><h2 title="nimble"></h2>
    <p class="a" title="A 9B decision model &amp; more.">x</p>
    <span class="bg-indigo-50 text-indigo-600 sm:x">decision</span>
    <span class="bg-cyan-50 text-cyan-500 sm:x">cloud</span>
    <span class="bg-[#ddf4ff] text-blue-600 sm:x">9b</span>
    <span title="1,234 downloads"></span></a></li></ul>'''

    def test_parses_listing(self):
        self.assertEqual(server.parse_decision_models(self.PAGE), [{
            "name": "nimble", "description": "A 9B decision model & more.",
            "capabilities": ["decision"], "sizes": ["9b"], "cloud": True, "downloads": 1234}])

    def test_unrecognised_markup_gives_empty_list(self):
        self.assertEqual(server.parse_decision_models("<html></html>"), [])


class EstimateFitTests(unittest.TestCase):
    def test_size_parsing_and_memory(self):
        for tag, memory in (("9b", 6.4), ("0.8b", 1.48), ("421m", 1.2526)):
            with self.subTest(tag=tag):
                result = server.estimate_fit(tag, {"available_ram_gb": 32})
                self.assertEqual(result["size"], tag)
                self.assertAlmostEqual(result["memory_gb"], memory)
        for tag in ("junk", None, "", "9b-extra", "0b"):
            with self.subTest(tag=tag):
                self.assertIsNone(server.estimate_fit(tag, {"available_ram_gb": 32}))

    def test_threshold_boundaries(self):
        # 5b requires 4 GB. Exercise exact boundaries and just above each.
        for available, label, level in (
            (4 / 0.6, "Perfect", "perfect"), (6.66, "Good", "good"),
            (5, "Good", "good"), (4.99, "Marginal", "marginal"),
            (4, "Marginal", "marginal"), (3.99, "Too Tight", "too_tight"),
        ):
            with self.subTest(available=available):
                result = server.estimate_fit("5b", {"available_ram_gb": available})
                self.assertEqual((result["fit_label"], result["fit_level"]), (label, level))

    def test_gpu_uses_vram_and_cpu_uses_available_ram(self):
        system = {"has_gpu": True, "gpu_vram_gb": 4, "available_ram_gb": 8, "total_ram_gb": 64}
        self.assertEqual(server.estimate_fit("9b", system)["fit_label"], "Too Tight")
        system["has_gpu"] = False
        self.assertEqual(server.estimate_fit("9b", system)["fit_label"], "Good")

    def test_missing_or_invalid_available_memory(self):
        for system in (None, {}, {"total_ram_gb": 64}, {"available_ram_gb": 0},
                       {"available_ram_gb": -1}, {"available_ram_gb": None},
                       {"has_gpu": True, "available_ram_gb": 64},
                       {"has_gpu": True, "gpu_vram_gb": 0, "available_ram_gb": 64}):
            with self.subTest(system=system):
                self.assertIsNone(server.estimate_fit("9b", system))
