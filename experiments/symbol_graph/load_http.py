"""Verify AC and CAS requests for one artifact using a loopback HTTP cache."""

import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from datadog import ROOT
from dwarf import digest
from load_disk import probe, verify
from load_symbols import INDEX, MODES


class Handler(BaseHTTPRequestHandler):
    """Test fixture retaining only the measured output and its action result."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def reply(self, status, body=b""):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def do_PUT(self):
        if (
            not re.fullmatch(r"/(cas|ac)/[0-9a-f]{64}", self.path)
            or "Content-Length" not in self.headers
        ):
            self.close_connection = True
            self.reply(400)
            return
        kind, key = self.path.strip("/").split("/")
        size = int(self.headers["Content-Length"])
        wanted = self.server.wanted
        # Drain other uploads without retaining archives, logs or binaries.
        if (
            kind == "cas"
            and key != wanted
            and key not in getattr(self.server, "additional", ())
            and not (getattr(self.server, "tree_member", "") and size < 65536)
        ) or size > getattr(self.server, "max_blob", 16 * 1024 * 1024):
            while size:
                chunk = self.rfile.read(min(size, 128 * 1024))
                if not chunk:
                    self.close_connection = True
                    return
                size -= len(chunk)
        else:
            body = self.rfile.read(size)
            if kind == "cas" and digest(body) != key:
                self.reply(400)
                return
            member = getattr(self.server, "tree_member", "")
            retain = kind == "cas" and (
                not member
                or member.encode() in body
                or key in self.server.additional
                or key == wanted
            )
            actions = getattr(self.server, "wanted_actions", (wanted,))
            if retain or (kind == "ac" and any(k.encode() in body for k in actions)):
                self.server.entries[self.path] = body
                self.server.trace.append(["PUT", self.path, len(body)])
        self.reply(200)

    def do_GET(self):
        data = self.server.entries.get(self.path)
        if data is None:
            self.reply(404)
            return
        self.server.trace.append([self.command, self.path, len(data)])
        self.reply(200, data)

    do_HEAD = do_GET


def check_trace():
    evidence = json.loads((ROOT / "evidence.json").read_text())
    trace = json.loads((ROOT / "http.json").read_text())
    index = evidence["outputs"]["a"]["index"]
    ac = "/ac/" + evidence["events"]["a"][INDEX]["action"]
    cas = "/cas/" + index["digest"]
    for path in (ac, cas):
        requests = [
            (verb, size) for verb, key, size in trace if key == path and verb != "HEAD"
        ]
        if (
            not requests
            or requests[0][0] != "PUT"
            or ("GET", requests[0][1]) not in requests
        ):
            raise ValueError(f"missing HTTP upload or retrieval for {path}")
        if path == cas and requests[0][1] != index["size"]:
            raise ValueError("unexpected CAS object length")
    print("Verified HTTP AC and CAS transfers")


def main():
    cold = json.loads((ROOT.parent / "cold.json").read_text())
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.entries = {}
        server.trace = []
        server.wanted = cold[MODES[-1]]["index"]["digest"]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            probe(
                [
                    "--disk_cache=",
                    f"--remote_cache=http://127.0.0.1:{server.server_port}",
                    "--remote_instance_name=",
                    "--remote_max_connections=4",
                    "--remote_accept_cached",
                    "--remote_upload_local_results",
                    "--noremote_cache_async",
                    "--noremote_cache_compression",
                ]
            )
        finally:
            server.shutdown()
            thread.join()
            (ROOT / "http.json").write_text(json.dumps(server.trace, indent=2))


if __name__ == "__main__":
    if "--verify-only" not in sys.argv:
        main()
    verify("remote cache hit")
    check_trace()
