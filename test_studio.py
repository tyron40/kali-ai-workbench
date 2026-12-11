import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Provider(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/v1/models" or self.headers.get("Authorization") != "Bearer fake-key":
            self.send_error(400)
            return
        body = b'{"data":[{"id":"mock-model"}]}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        message = request["messages"][-1]["content"]
        action, package = {
            "check": ("disk", ""),
            "invalid": ("shell", ""),
            "install": ("install", "jq"),
        }[message]
        if (self.path != "/v1/chat/completions" or request["model"] != "mock-model"
                or self.headers.get("Authorization") != "Bearer fake-key"):
            self.send_error(400)
            return
        result = {"reply": "Mock response", "action": action, "package": package}
        body = json.dumps({"choices": [{"message": {"content": json.dumps(result)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class Ollama(Provider):
    def respond(self, result):
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/api/tags":
            self.send_error(404)
            return
        self.respond({"models": [{"name": "test-local:latest"},
                                 {"name": "remote:latest", "remote_host": "ollama.com"}]})

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if (self.path != "/api/chat" or self.headers.get("Authorization")
                or request["model"] != "test-local:latest"
                or request["format"] != "json" or request["stream"] is not False):
            self.send_error(400)
            return
        self.respond({"message": {"content": json.dumps({"reply": "Checking disk", "action": "disk"})}})


class KaliVibeStudioTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        with socket.socket() as port:
            port.bind(("127.0.0.1", 0))
            self.port = port.getsockname()[1]
        with socket.socket() as port:
            port.bind(("127.0.0.1", 0))
            self.share_port = port.getsockname()[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.env = dict(os.environ, KALIVIBE_PORT=str(self.port),
                        KALIVIBE_SHARE_PORT=str(self.share_port), KALIVIBE_STATE=directory.name, OPENAI_API_KEY="")
        self.process = self.launch()

    def launch(self):
        process = subprocess.Popen([sys.executable, "-m", "src.main", "--gui"], stdout=subprocess.PIPE,
                                   text=True, env=self.env)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(lambda: process.terminate() if process.poll() is None else None)
        self.assertEqual(process.stdout.readline().strip(), "Dashboard  " + self.origin + "/")
        return process

    def call(self, path, body=None, origin=None, token=None, sharing=False, host=None):
        headers = {"Origin": origin or self.origin}
        if host:
            headers["Host"] = host
        if token:
            headers["Authorization"] = "Bearer " + token
        if isinstance(body, dict):
            body = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn = HTTPConnection("127.0.0.1", self.share_port if sharing else self.port, timeout=5)
        try:
            conn.request("POST" if body is not None else "GET", path, body, headers)
            response = conn.getresponse()
            raw = response.read()
            data = json.loads(raw) if response.getheader("Content-Type") == "application/json" else raw
            return response.status, data, dict(response.getheaders())
        finally:
            conn.close()

    def test_original_environment_config(self):
        self.process.terminate()
        self.process.wait()
        self.env.update(OPENAI_API_KEY="test-secret-should-not-be-returned", LLM_MODEL="test-model")
        self.process = self.launch()
        status, state, _ = self.call("/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["default_profile"], "environment")
        self.assertEqual(state["profiles"][0][3], "test-model")
        self.assertNotIn("test-secret", json.dumps(state))
        self.assertEqual(self.call("/api/delete-profile", {"id": "environment"})[0], 400)

    def test_provider_and_task(self):
        provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        self.addCleanup(provider.server_close)
        self.addCleanup(provider.shutdown)
        profile = {"name": "Mock", "key": "fake-key",
                   "endpoint": f"http://127.0.0.1:{provider.server_port}/v1"}
        self.assertEqual(self.call("/api/profile", profile, origin="http://example.invalid")[0], 403)
        self.assertEqual(self.call("/api/profile", profile)[0], 200)
        state = self.call("/api/state")[1]
        self.assertNotIn("fake-key", json.dumps(state))
        profile_id = state["profiles"][0][0]
        status, task, _ = self.call("/api/chat", {"message": "check", "id": profile_id})
        self.assertEqual(status, 200)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = self.call("/api/jobs/" + task["job"])[1]
            if result["status"] != "running":
                break
            time.sleep(0.03)
        self.assertEqual(result["status"], "complete")
        self.assertIn("Filesystem", result["output"])
        self.assertEqual(self.call("/api/chat", {"message": "invalid", "id": profile_id})[0], 400)
        approval = self.call("/api/chat", {"message": "install", "id": profile_id})[1]
        self.assertIn("approval", approval)
        self.assertNotIn("job", approval)
        self.assertEqual(approval["package"], "jq")
        self.assertEqual(self.call("/api/delete-profile", {"id": profile_id})[0], 200)
        self.assertEqual(self.call("/api/state")[1]["profiles"], [])

    def test_dashboard_works_without_sign_in(self):
        status, page, headers = self.call("/")
        self.assertEqual(status, 200)
        self.assertNotIn(b"inert", page)
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(self.call("/api/state")[0], 200)
        self.assertEqual(self.call("/api/state", host="example.invalid")[0], 403)
        status, result, _ = self.call("/api/chat", {"message": "memory"})
        self.assertEqual(status, 200)
        self.assertIn("job", result)

    def test_disk_request_runs_with_provider_selected(self):
        for message in ("disk space", "find the disc space", "do it for me"):
            status, result, _ = self.call("/api/chat", {
                "message": message, "id": "unavailable-provider", "previous": "find the disc space",
            })
            self.assertEqual(status, 200)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                job = self.call("/api/jobs/" + result["job"])[1]
                if job["status"] != "running":
                    break
                time.sleep(0.03)
            self.assertEqual(job["status"], "complete")
            self.assertIn("Filesystem", job["output"])

    def test_storage_report_survives_restart(self):
        status, result, _ = self.call("/api/chat", {"message": "run storage report"})
        self.assertEqual(status, 200)
        job_id = result["job"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            report = self.call("/api/jobs/" + job_id)[1]
            if report["status"] != "running":
                break
            time.sleep(0.03)
        self.assertIn(report["status"], {"complete", "completed with issues"})
        self.assertIn("== disk [complete] ==", report["output"])
        device_status = "complete" if report["status"] == "complete" else "failed"
        self.assertIn(f"== devices [{device_status}] ==", report["output"])
        self.process.terminate()
        self.process.wait()
        self.process = self.launch()
        state = self.call("/api/state")[1]
        self.assertTrue(state["host"])
        self.assertEqual(state["reports"][0][0], job_id)
        self.assertEqual(self.call("/api/reports/" + job_id)[1]["output"], report["output"])

    def test_openai_key_only_profile(self):
        self.assertEqual(self.call("/api/profile", {"kind": "openai"})[0], 400)
        status, saved, _ = self.call("/api/profile", {
            "key": "fake-openai-key",
        })
        self.assertEqual(status, 200)
        profile_id = saved["id"]
        self.assertEqual(self.call("/api/state")[1]["profiles"], [
            [profile_id, "OpenAI", "https://api.openai.com/v1", "gpt-4.1-mini", "openai"]
        ])
        self.assertEqual(self.call("/api/profile", {
            "id": profile_id, "kind": "openai", "name": "My OpenAI",
            "endpoint": "https://other.example/v1",
        })[0], 200)
        self.assertEqual(self.call("/api/profile", {
            "id": profile_id, "kind": "compatible", "name": "Custom",
            "model": "custom-model", "endpoint": "https://other.example/v1",
        })[0], 400)

    def test_local_model_discovery_and_persistence(self):
        ollama = ThreadingHTTPServer(("127.0.0.1", 0), Ollama)
        threading.Thread(target=ollama.serve_forever, daemon=True).start()
        self.addCleanup(ollama.server_close)
        self.addCleanup(ollama.shutdown)
        url = f"http://127.0.0.1:{ollama.server_port}"
        self.assertEqual(self.call("/api/ollama-models", {"endpoint": "https://example.org"})[0], 400)
        self.assertEqual(self.call("/api/ollama-models", {"endpoint": url})[1],
                         {"models": ["test-local:latest"]})
        profile = {"name": "Local", "kind": "ollama", "endpoint": url, "key": "ignored"}
        self.assertEqual(self.call("/api/profile", {**profile, "model": "remote:latest"})[0], 400)
        self.assertEqual(self.call("/api/profile", profile)[0], 200)
        self.process.terminate()
        self.process.wait()
        self.process = self.launch()
        profile_id, _, _, _, kind = self.call("/api/state")[1]["profiles"][0]
        self.assertEqual(kind, "ollama")
        status, result, _ = self.call("/api/chat", {"id": profile_id, "message": "What does the host storage look like"})
        self.assertEqual(status, 200)
        self.assertEqual(result["reply"], "Checking disk")
        self.assertIn("job", result)

    def test_screen_stop_and_revoke(self):
        status, pair, _ = self.call("/api/pair", {"name": "Desktop",
                                               "desktop": "https://desk.example/vnc.html"})
        self.assertEqual(status, 200)
        frame = b"\xff\xd8frame\xff\xd9"
        screen = "/api/screen/" + pair["id"]
        self.assertEqual(self.call("/api/state", sharing=True)[0], 404)
        self.assertEqual(self.call("/api/chat", {"message": "memory"}, sharing=True)[0], 404)
        self.assertEqual(self.call("/api/share", frame, token="invalid", sharing=True)[0], 403)
        code = pair["url"].split("#code=")[1]
        self.assertEqual(self.call("/api/share", frame, token=code, sharing=True)[0], 200)
        self.assertEqual(self.call(screen, sharing=True)[0], 404)
        self.assertEqual(self.call(screen)[1], frame)
        self.assertEqual(self.call("/api/share", b"", token=code, sharing=True)[0], 200)
        self.assertEqual(self.call(screen)[0], 404)
        self.assertEqual(self.call("/api/revoke", {"id": pair["id"]})[0], 200)
        self.assertEqual(self.call("/api/share", frame, token=code, sharing=True)[0], 403)
