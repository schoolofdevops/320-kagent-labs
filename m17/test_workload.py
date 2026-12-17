"""Offline tests for correlated M17 actor and tool receipts."""
import contextlib
import importlib.util
import io
import json
import pathlib
import sys
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError

ROOT = pathlib.Path(__file__).resolve().parents[1] / "platform/m17"
sys.path.insert(0, str(ROOT))
PATH = ROOT / "workload.py"
workload = None
if PATH.exists():
    spec = importlib.util.spec_from_file_location("m17_workload", PATH)
    workload = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(workload)

RID = "a" * 32


class Response:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self):
        return self.body


class WorkloadTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(workload, "workload implementation is missing")
        self.env = mock.patch.dict("os.environ", {
            "TEAM": "checkout", "NAMESPACE": "m17-demo",
            "KUBERNETES_SERVICE_HOST": "10.0.0.1",
            "KUBERNETES_SERVICE_PORT": "443",
        }, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_denied_egress_makes_no_request(self):
        with mock.patch.object(workload, "urlopen") as fetch:
            receipt = workload.call("payments-tool", "payments", RID)
        fetch.assert_not_called()
        self.assertEqual(receipt, dict(request_id=RID, actor="checkout-actor",
                         destination="payments-tool", target="payments",
                         egress="deny", tool_result=None))

    def test_allowed_call_correlates_tool_receipt(self):
        tool = dict(request_id=RID, tool="checkout-tool", target="payments",
                    status=403, release=None)
        error = HTTPError("http://checkout-tool", 403, "Forbidden", {},
                          io.BytesIO(json.dumps(tool).encode()))
        with mock.patch.object(workload, "urlopen", side_effect=error) as fetch:
            receipt = workload.call("checkout-tool", "payments", RID)
        self.assertEqual(receipt["tool_result"], tool)
        self.assertEqual(receipt["egress"], "allow")
        self.assertEqual(fetch.call_args.args[0],
                         f"http://checkout-tool:8080/lookup/payments/{RID}")

    def test_allowed_call_rejects_mismatched_or_malformed_receipts(self):
        valid = dict(request_id=RID, tool="checkout-tool", target="checkout",
                     status=200, release="v1")
        for change in ({"request_id": "b" * 32}, {"tool": "payments-tool"},
                       {"target": "payments"}, {"status": 403},
                       {"status": 200, "release": None}, {"extra": 1}):
            with self.subTest(change=change), mock.patch.object(
                    workload, "urlopen", return_value=Response(valid | change)):
                with self.assertRaises(ValueError):
                    workload.call("checkout-tool", "checkout", RID)

    def test_network_error_is_not_a_denial(self):
        with mock.patch.object(workload, "urlopen", side_effect=URLError("offline")):
            with self.assertRaises(URLError):
                workload.call("checkout-tool", "checkout", RID)

    def test_tool_reads_release_with_service_account_credentials(self):
        with mock.patch("builtins.open", mock.mock_open(read_data="secret-token")), \
             mock.patch.object(workload.ssl, "create_default_context") as tls, \
             mock.patch.object(workload, "urlopen", return_value=Response(
                 {"data": {"release": "v7"}})) as fetch:
            result = workload.lookup("payments", RID)
        request = fetch.call_args.args[0]
        self.assertEqual(request.full_url, "https://10.0.0.1:443/api/v1/namespaces/m17-demo/configmaps/payments-release")
        self.assertEqual(request.get_header("Authorization"), "Bearer secret-token")
        tls.assert_called_once()
        self.assertEqual(result, dict(request_id=RID, tool="checkout-tool",
                         target="payments", status=200, release="v7"))

    def test_forbidden_must_match_kubernetes_reason_identity_and_object(self):
        message = 'configmaps "payments-release" is forbidden: User "system:serviceaccount:m17-demo:checkout-tool" cannot get resource'
        def error(body):
            return HTTPError("https://api", 403, "Forbidden", {}, io.BytesIO(json.dumps(body).encode()))
        good = {"kind": "Status", "reason": "Forbidden", "message": message}
        with mock.patch("builtins.open", mock.mock_open(read_data="token")), \
             mock.patch.object(workload.ssl, "create_default_context"), \
             mock.patch.object(workload, "urlopen", side_effect=error(good)):
            self.assertEqual(workload.lookup("payments", RID)["status"], 403)
        for body in (good | {"reason": "Other"}, good | {"message": message.replace("checkout-tool", "payments-tool")},
                     good | {"message": message.replace("payments-release", "checkout-release")}):
            with self.subTest(body=body), mock.patch("builtins.open", mock.mock_open(read_data="token")), \
                 mock.patch.object(workload.ssl, "create_default_context"), \
                 mock.patch.object(workload, "urlopen", side_effect=error(body)):
                with self.assertRaises(HTTPError):
                    workload.lookup("payments", RID)

    def test_invalid_input_is_rejected_before_network(self):
        for target, request_id in (("other", RID), ("checkout", "A" * 32),
                                   ("checkout", "a" * 31)):
            with self.subTest(target=target, request_id=request_id), \
                 mock.patch.object(workload, "urlopen") as fetch:
                with self.assertRaises(ValueError):
                    workload.call("checkout-tool", target, request_id)
                fetch.assert_not_called()

    def test_http_lookup_emits_matching_independent_receipt(self):
        receipt = dict(request_id=RID, tool="checkout-tool", target="checkout",
                       status=200, release="v1")
        handler = object.__new__(workload.Handler)
        handler.path = f"/lookup/checkout/{RID}"
        handler.wfile = io.BytesIO()
        handler.send_response = mock.Mock()
        handler.send_header = mock.Mock()
        handler.end_headers = mock.Mock()
        output = io.StringIO()
        with mock.patch.object(workload, "lookup", return_value=receipt), \
             contextlib.redirect_stdout(output):
            handler.do_GET()
        self.assertEqual(json.loads(output.getvalue()), receipt)
        self.assertEqual(json.loads(handler.wfile.getvalue()), receipt)
        handler.send_response.assert_called_once_with(200)

    def test_http_health_does_not_request_kubernetes(self):
        handler = object.__new__(workload.Handler)
        handler.path = "/health"
        handler.send_response = mock.Mock()
        handler.end_headers = mock.Mock()
        with mock.patch.object(workload, "lookup") as lookup:
            handler.do_GET()
        lookup.assert_not_called()
        handler.send_response.assert_called_once_with(200)


if __name__ == "__main__":
    unittest.main()
