import copy
import importlib
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1] / "platform/m14"
sys.path.insert(0, str(ROOT))


class CorrelationTests(unittest.TestCase):
    def setUp(self):
        self.nonce = "1" * 32
        self.answer = f"M14 {self.nonce} baseline"
        self.command = (f"printf '%s' 'baseline' > /data/workspace/m14-marker && "
                        f"printf '{self.answer}'")
        self.call = {"metadata": {"kagent.dev/a2a/part-type": "function_call"},
                     "data": {"args": {"command": self.command},
                              "id": "m14_" + self.nonce, "name": "Bash"}}
        self.response = {"metadata": {"kagent.dev/a2a/part-type": "function_response"},
                         "data": {"id": "m14_" + self.nonce, "name": "Bash",
                                  "response": {"result": self.answer}}}
        self.task = {"artifacts": [{"parts": [self.response, {"text": self.answer}, self.call]}]}
        self.use = {"event": "tool_use", "operation": self.nonce, "action": "WRITE"}
        self.receipt = {"event": "tool_result", "operation": self.nonce, "success": True,
                        "action": "WRITE", "value": "baseline"}
        self.logs = [self.use, self.receipt]

    def validate(self):
        module = importlib.import_module("correlation")
        return module.validate_turn(self.task, "\n".join(map(json.dumps, self.logs)),
                                    self.nonce, "WRITE baseline", "baseline")

    def test_order_independent_captured_envelope(self):
        self.assertEqual(self.validate(), self.receipt)

    def test_invalid_task_parts(self):
        original = copy.deepcopy(self.task)
        mutations = [
            lambda p: p.append(copy.deepcopy(p[2])),
            lambda p: p[0]["data"]["response"].__setitem__("result", "wrong"),
            lambda p: p[2]["data"]["args"].__setitem__("command", self.command + " "),
            lambda p: p[1].__setitem__("data", {}),
            lambda p: p[0]["data"].__setitem__("id", "other"),
            lambda p: p.append({"text": "unexpected"}),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.task = copy.deepcopy(original)
                mutate(self.task["artifacts"][0]["parts"])
                with self.assertRaises(ValueError):
                    self.validate()

    def test_missing_duplicate_or_wrong_receipts(self):
        for logs in ([self.use], [self.receipt], [self.use, self.receipt, self.receipt],
                     [self.use, dict(self.receipt, value="source")],
                     [dict(self.use, action="READ"), self.receipt]):
            with self.subTest(logs=logs):
                self.logs = logs
                with self.assertRaises(ValueError):
                    self.validate()


if __name__ == "__main__":
    unittest.main()
