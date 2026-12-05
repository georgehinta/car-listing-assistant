"""Tests for services.ollama_client against a local stub HTTP server (no real Ollama needed)."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from services.ollama_client import (
    InputTooLargeError,
    InvalidJSONError,
    OllamaClient,
    OllamaError,
    estimate_tokens,
)

CHAT_RESPONSE = {
    "model": "qwen3:8b",
    "message": {"role": "assistant", "content": '{"ok": true}'},
    "done": True,
    "done_reason": "stop",
    "total_duration": 11_018_293_900,
    "load_duration": 10_619_745_100,
    "prompt_eval_count": 27,
    "prompt_eval_duration": 259_538_000,
    "eval_count": 6,
    "eval_duration": 130_078_000,
}


class StubOllama(BaseHTTPRequestHandler):
    requests: list = []
    chat_response: dict = CHAT_RESPONSE
    chat_status: int = 200

    def log_message(self, *args):
        pass

    def _send(self, status, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        StubOllama.requests.append(("GET", self.path, None))
        routes = {
            "/api/version": {"version": "0.40.16"},
            "/api/tags": {"models": [{"name": "qwen3:14b"}, {"name": "qwen3:8b"}]},
            "/api/ps": {"models": [{"name": "qwen3:8b", "size": 10, "size_vram": 10}]},
        }
        self._send(200, routes[self.path]) if self.path in routes else self._send(404, {"error": "not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        StubOllama.requests.append(("POST", self.path, body))
        if self.path == "/api/chat":
            self._send(StubOllama.chat_status, StubOllama.chat_response)
        else:
            self._send(200, {"done": True})


class OllamaClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), StubOllama)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        StubOllama.requests = []
        StubOllama.chat_response = CHAT_RESPONSE
        StubOllama.chat_status = 200
        self.client = OllamaClient(base_url=self.base_url + "/", timeout_seconds=5, max_output_tokens=600)

    def last_body(self):
        return StubOllama.requests[-1][2]

    def test_metadata_endpoints(self):
        self.assertEqual(self.client.version(), "0.40.16")
        self.assertEqual(self.client.list_models(), ["qwen3:14b", "qwen3:8b"])
        self.assertEqual(self.client.loaded_models()[0]["size_vram"], 10)

    def test_chat_builds_payload_and_parses_metrics(self):
        result = self.client.chat(
            [{"role": "user", "content": "hi"}], system="Be brief.", format="json", options={"temperature": 0}
        )
        body = self.last_body()
        self.assertEqual(body["model"], "qwen3:8b")
        self.assertFalse(body["stream"])
        self.assertFalse(body["think"])
        self.assertEqual(body["format"], "json")
        self.assertEqual(body["keep_alive"], "5m")
        self.assertEqual(body["options"], {"temperature": 0, "num_predict": 600})
        self.assertEqual(body["messages"][0], {"role": "system", "content": "Be brief."})

        self.assertEqual(result.json(), {"ok": True})
        self.assertEqual((result.prompt_tokens, result.output_tokens), (27, 6))
        self.assertEqual(result.load_ms, 10619.7)
        self.assertEqual(result.eval_ms, 130.1)
        self.assertEqual(result.output_tokens_per_second, round(6 / 0.1301, 2))
        self.assertFalse(result.truncated)
        self.assertGreater(result.latency_ms, 0)

    def test_per_call_overrides(self):
        self.client.generate("hi", model="qwen3:14b", max_output_tokens=50, keep_alive="0", think=True)
        body = self.last_body()
        self.assertEqual(body["model"], "qwen3:14b")
        self.assertEqual(body["options"]["num_predict"], 50)
        self.assertEqual(body["keep_alive"], "0")
        self.assertTrue(body["think"])
        self.assertNotIn("format", body)

    def test_schema_format_is_passed_through(self):
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
        self.client.generate("hi", format=schema)
        self.assertEqual(self.last_body()["format"], schema)

    def test_input_budget_enforced_before_request(self):
        client = OllamaClient(base_url=self.base_url, max_input_tokens=10)
        with self.assertRaises(InputTooLargeError):
            client.generate("x" * 100)
        self.assertEqual(StubOllama.requests, [])

    def test_invalid_json_and_truncation(self):
        StubOllama.chat_response = dict(CHAT_RESPONSE, message={"content": "not json"}, done_reason="length")
        result = self.client.generate("hi")
        self.assertTrue(result.truncated)
        with self.assertRaises(InvalidJSONError) as ctx:
            result.json()
        self.assertIs(ctx.exception.result, result)

    def test_http_error_surfaces_ollama_message(self):
        StubOllama.chat_status = 404
        StubOllama.chat_response = {"error": "model 'nope' not found"}
        with self.assertRaisesRegex(OllamaError, "HTTP 404: model 'nope' not found"):
            self.client.generate("hi", model="nope")

    def test_unreachable_server(self):
        client = OllamaClient(base_url="http://127.0.0.1:1", timeout_seconds=2)
        with self.assertRaisesRegex(OllamaError, "Cannot reach Ollama"):
            client.version()

    def test_unload_sends_zero_keep_alive(self):
        self.client.unload("qwen3:8b")
        self.assertEqual(StubOllama.requests[-1], ("POST", "/api/generate", {"model": "qwen3:8b", "keep_alive": 0}))

    def test_estimate_tokens(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("abcde"), 2)


if __name__ == "__main__":
    unittest.main()
