"""Loopback-only Wave A fixture runtime. Never contacts model vendors."""

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
from threading import Thread
from urllib.parse import urlsplit

import uvicorn


class ModelFixture(BaseHTTPRequestHandler):
    def reply(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def allowed(self):
        provider = self.path.split("/")[1]
        expected = "synthetic-platform-fixture" if provider == "groq" else "synthetic-connection-fixture"
        return provider in ("openai", "groq", "openrouter") and self.headers.get("Authorization") == f"Bearer {expected}"

    def do_GET(self):
        self.reply(200, {}) if self.allowed() else self.reply(401, {})

    def do_POST(self):
        if not self.allowed():
            self.reply(401, {})
            return
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 512 * 1024:
            self.reply(413, {})
            return
        request = json.loads(self.rfile.read(length))
        tool_request = request.get("tools") and not any(message["role"] == "tool" for message in request["messages"])
        if tool_request:
            message = {"role": "assistant", "tool_calls": [{
                "id": "fixture-refund", "type": "function",
                "function": {"name": "orders_refund", "arguments": '{"order_id":"4821","amount":"49.90"}'},
            }]}
        else:
            message = {"role": "assistant", "content": "Fixture refund reviewed."}
        usage = {"prompt_tokens": 4, "completion_tokens": 2}
        if self.path.startswith("/openai/") and tool_request:
            usage.pop("prompt_tokens")
        if self.path.startswith("/openrouter/"):
            usage.pop("completion_tokens")
        self.reply(200, {"model": request["model"], "provider": "OpenAI",
                         "choices": [{"message": message}], "usage": usage})

    def log_message(self, *_):
        pass


def main():
    db = urlsplit(os.environ["DATABASE_URL"])
    if (db.hostname, db.port, db.path) != ("127.0.0.1", 55437, "/legible_test"):
        raise SystemExit("The provider fixture only runs against the isolated loopback browser database.")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.providers import ENDPOINTS

    with ThreadingHTTPServer(("127.0.0.1", 0), ModelFixture) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        expires = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        routes = []
        for provider in ENDPOINTS:
            ENDPOINTS[provider] = f"http://127.0.0.1:{server.server_port}/{provider}/v1"
            routes.append({
                "provider_id": provider, "model_id": f"fixture-{provider}", "status": "approved",
                "modes": ["hosted_free"] if provider == "groq" else ["byok"],
                "revision": "fixture-v1", "expires_at": expires, "disclosure": "Synthetic loopback fixture.",
                "supports_tools": True, "max_input_tokens": 15000, "max_output_tokens": 1000,
                "tariff": "verified_zero", "no_billable_overflow": True,
                "quota_scope": "fixture", "requests_per_minute": 100, "tokens_per_minute": 2_000_000,
                "requests_per_day": 500, "tokens_per_day": 9_000_000,
                **({"upstream": "openai", "serving_name": "OpenAI"} if provider == "openrouter" else {}),
            })
        os.environ.update({
            "BYOK_ENABLED": "true",
            "BYOK_KEYRING": json.dumps({"v1": "c1" * 32}),  # Synthetic test-only vault.
            "PROVIDER_ROUTES": json.dumps(routes),
            "HOSTED_PROVIDER_KEYS": json.dumps({"groq": "synthetic-platform-fixture"}),
        })
        try:
            uvicorn.run("app.main:app", host="127.0.0.1", port=8019, access_log=False)
        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    main()
