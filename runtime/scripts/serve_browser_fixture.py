"""Serve deterministic model replies for the local production-journey test."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json


class RefundFixture(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 512 * 1024:
            self.send_error(413)
            return
        request = json.loads(self.rfile.read(length))
        if request.get("tools") and not any(msg["role"] == "tool" for msg in request["messages"]):
            message = {"role": "assistant", "tool_calls": [{
                "id": "fixture-refund",
                "type": "function",
                "function": {
                    "name": "orders_refund",
                    "arguments": '{"order_id":"4821","amount":"49.90"}',
                },
            }]}
        else:
            message = {"role": "assistant", "content": "Fixture refund reviewed."}
        response = json.dumps({
            "choices": [{"message": message}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8018)
    with ThreadingHTTPServer(("127.0.0.1", parser.parse_args().port), RefundFixture) as server:
        print(f"Refund browser fixture listening on loopback port {server.server_port}", flush=True)
        server.serve_forever()
