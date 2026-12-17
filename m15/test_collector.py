import gzip
import importlib.util
import io
import json
import http.client
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

COLLECTOR = Path(__file__).resolve().parents[1] / "platform/m15/collector.py"


class CollectorTest(unittest.TestCase):
    def test_rejection_marker_before_during_after_and_invalid_inputs(self):
        spec = importlib.util.spec_from_file_location("m15_collector_fault", COLLECTOR)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        request = ExportTraceServiceRequest()
        spans = request.resource_spans.add().scope_spans.add().spans
        for sid in (1, 2):
            span = spans.add()
            span.trace_id = bytes([sid]) * 16
            span.span_id = bytes([sid]) * 8
            span.name = "fixture"
            attr = span.attributes.add()
            attr.key = "a2a.task.id"
            attr.value.string_value = f"task-{sid}"
            attr = span.attributes.add()
            attr.key = "gen_ai.tool.call.id"
            attr.value.string_value = f"call-{sid}"
            attr = span.attributes.add()
            attr.key = "gcp.vertex.agent.tool_response"
            attr.value.string_value = "never-log-this"
        output = io.StringIO()
        with TemporaryDirectory() as directory:
            marker = Path(directory) / "reject"
            server = module.make_server("127.0.0.1", 0, output, marker_path=marker)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{server.server_port}"

            def post(body, encoding=None):
                headers = {"Content-Type": "application/x-protobuf"}
                if encoding:
                    headers["Content-Encoding"] = encoding
                return urllib.request.urlopen(urllib.request.Request(url + "/v1/traces", body, headers))

            try:
                payload = gzip.compress(request.SerializeToString())
                with post(payload, "gzip") as response:
                    self.assertEqual(response.status, 200)
                self.assertEqual(len(output.getvalue().splitlines()), 2)
                no_call = spans.add()
                no_call.trace_id = b"\x03" * 16
                no_call.span_id = b"\x03" * 8
                no_call.name = "execute_tool lookup_release"
                attr = no_call.attributes.add()
                attr.key = "a2a.task.id"
                attr.value.string_value = "task-3"
                no_task = spans.add()
                no_task.trace_id = b"\x04" * 16
                no_task.span_id = b"\x04" * 8
                no_task.name = "execute_tool lookup_release"
                attr = no_task.attributes.add()
                attr.key = "gen_ai.tool.call.id"
                attr.value.string_value = "call-without-task"
                payload = gzip.compress(request.SerializeToString())
                marker.touch()
                with urllib.request.urlopen(url + "/ready") as response:
                    self.assertEqual(response.status, 200)
                with post(payload, "gzip") as response:
                    self.assertEqual(response.status, 200)
                self.assertEqual(len(output.getvalue().splitlines()), 6)
                spans[0].name = "execute_tool lookup_release"
                payload = gzip.compress(request.SerializeToString())
                with self.assertRaises(urllib.error.HTTPError) as error:
                    post(payload, "gzip")
                self.assertEqual(error.exception.code, 503)
                lines = output.getvalue().splitlines()
                self.assertEqual(len(lines), 7)
                self.assertEqual(json.loads(lines[-1]), {
                    "event": "export_rejected", "http_status": 503,
                    "spans": [
                        {"trace_id": "01" * 16, "task_id": "task-1",
                         "span_id": "01" * 8, "name": "execute_tool lookup_release", "call_id": "call-1"},
                        {"trace_id": "02" * 16, "task_id": "task-2",
                         "span_id": "02" * 8, "name": "fixture", "call_id": "call-2"},
                        {"trace_id": "03" * 16, "task_id": "task-3",
                         "span_id": "03" * 8, "name": "execute_tool lookup_release", "call_id": None},
                    ]})
                for body, encoding in ((b"bad gzip", "gzip"), (b"bad protobuf", None)):
                    with self.assertRaises(urllib.error.HTTPError) as error:
                        post(body, encoding)
                    self.assertEqual(error.exception.code, 400)
                self.assertEqual(len(output.getvalue().splitlines()), 7)
                marker.unlink()
                with post(payload, "gzip") as response:
                    self.assertEqual(response.status, 200)
                self.assertEqual(len(output.getvalue().splitlines()), 11)
                self.assertNotIn("never-log-this", output.getvalue())
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

    def test_chunked_gzip_export(self):
        spec = importlib.util.spec_from_file_location("m15_collector_chunked", COLLECTOR)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        output = io.StringIO()
        server = module.make_server("127.0.0.1", 0, output)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
            request = ExportTraceServiceRequest()
            span = request.resource_spans.add().scope_spans.add().spans.add()
            span.trace_id = b"\x03" * 16
            span.span_id = b"\x04" * 8
            span.name = "chunked"
            payload = gzip.compress(request.SerializeToString())
            conn.request("POST", "/v1/traces", body=iter([payload[:5], payload[5:]]),
                         headers={"Content-Type": "application/x-protobuf", "Content-Encoding": "gzip"},
                         encode_chunked=True)
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            response.read()
            conn.close()
            self.assertEqual(json.loads(output.getvalue())["name"], "chunked")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_http_protobuf_gzip_and_private_decoded_capture(self):
        self.assertTrue(COLLECTOR.is_file(), "collector implementation is missing")
        spec = importlib.util.spec_from_file_location("m15_collector", COLLECTOR)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        request = ExportTraceServiceRequest()
        resource = request.resource_spans.add()
        attr = resource.resource.attributes.add()
        attr.key = "service.name"
        attr.value.string_value = "fixture"
        span = resource.scope_spans.add().spans.add()
        span.trace_id = bytes.fromhex("01" * 16)
        span.span_id = bytes.fromhex("02" * 8)
        span.name = "a2a.request"
        span.start_time_unix_nano = 10
        span.end_time_unix_nano = 30
        attr = span.attributes.add()
        attr.key = "a2a.task.id"
        attr.value.string_value = "task-1"
        attr = span.attributes.add()
        attr.key = "gen_ai.tool.call.arguments"
        attr.value.string_value = "secret payload"
        attr = span.attributes.add()
        attr.key = "gcp.vertex.agent.tool_response"
        attr.value.string_value = "legacy sensitive payload"
        output = io.StringIO()
        if True:
            server = module.make_server("127.0.0.1", 0, output)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/v1/traces"
                with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/ready") as response:
                    self.assertEqual(response.status, 200)
                req = urllib.request.Request(url, gzip.compress(request.SerializeToString()),
                                             {"Content-Type": "application/x-protobuf",
                                              "Content-Encoding": "gzip"})
                with urllib.request.urlopen(req) as response:
                    self.assertEqual(response.status, 200)
                record = json.loads(output.getvalue().strip())
                self.assertEqual(record["trace_id"], "01" * 16)
                self.assertEqual(record["span_id"], "02" * 8)
                self.assertEqual(record["attributes"]["a2a.task.id"], "task-1")
                self.assertEqual(record["service"], "fixture")
                self.assertEqual(record["duration_ns"], 20)
                self.assertTrue(record["content_present"]["gen_ai.tool.call.arguments"])
                self.assertTrue(record["content_present"]["gcp.vertex.agent.tool_response"])
                self.assertFalse(record["content_present"]["gen_ai.tool.call.result"])
                self.assertFalse(record["content_present"]["gcp.vertex.agent.tool_call_args"])
                self.assertNotIn("secret payload", output.getvalue())
                self.assertNotIn("legacy sensitive payload", output.getvalue())
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(urllib.request.Request(url, b"not protobuf",
                                           {"Content-Type": "application/x-protobuf"}))
                self.assertEqual(error.exception.code, 400)
                self.assertEqual(len(output.getvalue().splitlines()), 1)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == "__main__":
    unittest.main()
