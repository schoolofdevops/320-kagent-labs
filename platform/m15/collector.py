"""Small, non-production OTLP/HTTP protobuf trace receiver for the M15 fixture."""
import gzip
import json
import sys
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MAX_BYTES = 8 * 1024 * 1024
SAFE = {"a2a.task.id", "a2a.task.state", "gen_ai.conversation.id",
        "gen_ai.operation.name", "gen_ai.agent.name", "gen_ai.agent.id",
        "gen_ai.tool.name", "gen_ai.tool.call.id", "error.type",
        "kagent.runtime", "kagent.invocation.segment", "kagent.invocation.disposition"}
CONTENT = {"gen_ai.input.messages", "gen_ai.output.messages",
           "gen_ai.tool.call.arguments", "gen_ai.tool.call.result",
           "gcp.vertex.agent.tool_call_args", "gcp.vertex.agent.tool_response"}


def varint(data, pos):
    result = 0
    for shift in range(0, 70, 7):
        if pos >= len(data):
            raise ValueError("truncated varint")
        byte = data[pos]
        pos += 1
        result |= (byte & 127) << shift
        if not byte & 128:
            return result, pos
    raise ValueError("invalid varint")


def fields(data):
    pos = 0
    while pos < len(data):
        tag, pos = varint(data, pos)
        number, wire = tag >> 3, tag & 7
        if not number:
            raise ValueError("invalid field")
        if wire == 0:
            value, pos = varint(data, pos)
        elif wire in (1, 2, 5):
            if wire == 2:
                size, pos = varint(data, pos)
            else:
                size = 8 if wire == 1 else 4
            if size > len(data) - pos:
                raise ValueError("truncated field")
            value, pos = data[pos:pos + size], pos + size
        else:
            raise ValueError("unsupported wire type")
        yield number, wire, value


def nested(data, number):
    return [value for n, wire, value in fields(data) if n == number and wire == 2]


def text(data):
    return data.decode("utf-8")


def attributes(data):
    result = {}
    for item in data:
        key = nested(item, 1)
        value = nested(item, 2)
        if not key or not value:
            continue
        name = text(key[0])
        if name in CONTENT:
            result[name] = True
        elif name in SAFE or name == "service.name":
            entries = list(fields(value[0]))
            if entries:
                _, wire, raw = entries[0]
                result[name] = text(raw) if wire == 2 else raw
    return result


def decode(data):
    records = []
    for resource_spans in nested(data, 1):
        resource = nested(resource_spans, 1)
        resource_attrs = attributes(nested(resource[0], 1)) if resource else {}
        for scope in nested(resource_spans, 2):
            for raw in nested(scope, 2):
                values = list(fields(raw))
                def first(number, default):
                    return next((v for n, _, v in values if n == number), default)
                attrs = attributes([v for n, w, v in values if n == 9 and w == 2])
                start = int.from_bytes(first(7, b""), "little")
                end = int.from_bytes(first(8, b""), "little")
                records.append({
                    "trace_id": first(1, b"").hex(), "span_id": first(2, b"").hex(),
                    "parent_span_id": first(4, b"").hex(), "name": text(first(5, b"")),
                    "service": resource_attrs.get("service.name", ""),
                    "start_time_unix_nano": start, "end_time_unix_nano": end,
                    "duration_ns": end - start,
                    "attributes": {k: v for k, v in attrs.items() if k in SAFE},
                    "content_present": {k: k in attrs for k in sorted(CONTENT)},
                })
    return records


def make_server(host, port, output, marker_path=Path("/tmp/m15-reject-exports")):
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            self.send_response(200 if self.path == "/ready" else 404)
            self.end_headers()

        def read_body(self):
            transfer = self.headers.get("Transfer-Encoding")
            if transfer is not None:
                if transfer.lower().strip() != "chunked" or self.headers.get("Content-Length") is not None:
                    raise ValueError("invalid transfer encoding")
                parts = []
                total = 0
                while True:
                    line = self.rfile.readline(8193)
                    if len(line) > 8192 or not line.endswith(b"\r\n"):
                        raise ValueError("invalid chunk header")
                    size = int(line[:-2].split(b";", 1)[0], 16)
                    if size < 0 or size > MAX_BYTES - total:
                        raise ValueError("body too large")
                    if not size:
                        # Trailers are not used by the exporter; reject them.
                        if self.rfile.readline(8193) != b"\r\n":
                            raise ValueError("unsupported trailer")
                        return b"".join(parts)
                    chunk = self.rfile.read(size)
                    if len(chunk) != size or self.rfile.read(2) != b"\r\n":
                        raise ValueError("truncated chunk")
                    total += size
                    parts.append(chunk)
            length = int(self.headers.get("Content-Length", "-1"))
            if not 0 <= length <= MAX_BYTES:
                raise ValueError("invalid length")
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError("truncated body")
            return body

        def do_POST(self):
            if self.path != "/v1/traces":
                self.send_error(404)
                return
            if self.headers.get_content_type() != "application/x-protobuf":
                self.send_error(415)
                return
            try:
                data = self.read_body()
                encoding = self.headers.get("Content-Encoding", "identity")
                if encoding == "gzip":
                    import io
                    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                        data = stream.read(MAX_BYTES + 1)
                elif encoding != "identity":
                    raise ValueError("unsupported encoding")
                if len(data) > MAX_BYTES:
                    raise ValueError("body too large")
                records = decode(data)
                with lock:
                    if Path(marker_path).exists() and any(
                        r["name"] == "execute_tool lookup_release"
                        and isinstance(r["attributes"].get("a2a.task.id"), str)
                        and r["attributes"]["a2a.task.id"]
                        and isinstance(r["attributes"].get("gen_ai.tool.call.id"), str)
                        and r["attributes"]["gen_ai.tool.call.id"]
                        for r in records
                    ):
                        event = {
                            "event": "export_rejected", "http_status": 503,
                            "spans": [
                                {"trace_id": r["trace_id"],
                                 "task_id": r["attributes"]["a2a.task.id"],
                                 "span_id": r["span_id"], "name": r["name"],
                                 "call_id": r["attributes"].get("gen_ai.tool.call.id")}
                                for r in records
                                if isinstance(r["attributes"].get("a2a.task.id"), str)
                                and r["attributes"]["a2a.task.id"]
                            ],
                        }
                        print(json.dumps(event, separators=(",", ":")), file=output, flush=True)
                        self.send_error(503)
                        return
                    for record in records:
                        print(json.dumps(record, separators=(",", ":")), file=output, flush=True)
            except (ValueError, UnicodeDecodeError, EOFError, OSError, zlib.error):
                self.send_error(400)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.send_header("Content-Length", "0")
            self.end_headers()

    return ThreadingHTTPServer((host, port), Handler)


if __name__ == "__main__":
    make_server("0.0.0.0", 4318, sys.stdout).serve_forever()
