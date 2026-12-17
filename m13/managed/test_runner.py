import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2] / "platform" / "m13" / "managed"
sys.path.insert(0, str(ROOT))
import run


class RunnerTest(unittest.TestCase):
    def test_tool_versions_and_missing_tools_fail_closed(self):
        self.assertTrue(hasattr(run, "check_tools"), "tool version preflight missing")
        good = {("kagent", "version"): '{"kagent_version":"1.0.2"}',
                ("kubectl-ate", "--version"): "kubectl-ate version v1.0.0 build"}
        def check(overrides=None):
            responses = dict(good)
            responses.update(overrides or {})
            def command(args):
                result = responses[tuple(args)]
                if isinstance(result, Exception):
                    raise result
                return result
            with patch.object(run, "command", side_effect=command):
                run.check_tools()
        check()
        for override in ({("kagent", "version"): '{"kagent_version":"1.0.1"}'},
                         {("kubectl-ate", "--version"): "kubectl-ate version v1.0.1 build"},
                         {("kagent", "version"): FileNotFoundError("kagent")},
                         {("kubectl-ate", "--version"): FileNotFoundError("kubectl-ate")}):
            with self.subTest(override=override), self.assertRaises((ValueError, FileNotFoundError)):
                check(override)

    def test_runner_journals_creates_and_correlates_both_stages(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config"
            config.write_text("config")
            anchor = root / "anchor"
            anchor.write_text(json.dumps({"run": "m12-" + "a" * 16,
                                          "user": "m12-" + "a" * 16 + "@example.invalid",
                                          "context": "kind-test", "clusterUID": "uid"}))
            out = root / "out"
            out.mkdir()
            obj = {"kind": "ConfigMap", "metadata": {"name": "sample"}}
            records = []
            checks = []
            class Forward:
                def poll(self): return None
                def terminate(self): pass
                def wait(self, timeout): pass
            def command(args, data=None, timeout=120):
                if args[:3] == ["kind", "get", "clusters"]: return "test\n"
                if args[:3] == ["kind", "get", "kubeconfig"]: return "config"
                if "jsonpath={.clusters[0].cluster.server}" in args: return "server"
                if "jsonpath={.metadata.uid}" in args: return "uid"
                if args == ["kagent", "version"]: return '{"kagent_version":"1.0.2"}'
                if args == ["kubectl-ate", "--version"]: return "kubectl-ate version v1.0.0 build"
                if args == ["kagent", "--version"]:
                    raise AssertionError("kagent requires the version subcommand")
                if "create" in args and "-f" in args:
                    pending = json.loads((out / "journal.json").read_text())["pending"]
                    self.assertEqual(pending, {"type": "object", "kind": "ConfigMap", "name": "sample"})
                    return json.dumps({"metadata": {"name": "sample", "uid": "object-uid"}})
                if "session" in args and "create" in args:
                    agent = args[args.index("--agent") + 1]
                    pending = json.loads((out / "journal.json").read_text())["pending"]
                    self.assertEqual(pending, {"type": "session", "name": agent})
                    return json.dumps({"session": {"id": "a" * 36,
                                                   "agent": {"ref": {"name": agent, "namespace": "kagent"}}}})
                return ""
            def rpc(port, agent, user, method, params):
                task = {"id": agent, "contextId": "a" * 36, "status": {"state": "TASK_STATE_COMPLETED"}}
                return {"task": task} if method == "SendMessage" else task
            def current(task, context, task_id, stage):
                return {"stage": stage}
            def observe(log, stage, cumulative):
                checks.append((stage, list(cumulative)))
            def cleanup(journal, backend):
                records.append(journal.read())
            recovery = types.SimpleNamespace(cleanup=cleanup, Backend=lambda *args: args)
            def popen(*args, **kwargs):
                (out / "forward.log").write_text("Forwarding from 127.0.0.1:18096")
                return Forward()
            with patch.object(sys, "argv", ["run", str(config), "kind-test", str(out), "--anchor", str(anchor)]), \
                 patch.object(run, "command", side_effect=command), patch.object(run, "resources", return_value=[obj]), \
                 patch.object(run, "rpc", side_effect=rpc), patch.object(run, "validate_current", side_effect=current), \
                 patch.object(run, "validate_stage_observations", side_effect=observe), \
                 patch.object(run.subprocess, "Popen", side_effect=popen), patch.dict(sys.modules, {"recover": recovery}):
                self.assertEqual(run.main(), 0)
            self.assertEqual(checks, [("parent", [{"stage": "parent"}]),
                                      ("remote", [{"stage": "parent"}, {"stage": "remote"}])])
            self.assertEqual(records[0]["target"], json.loads((out / "target.json").read_text()))
            self.assertEqual(records[0]["objects"], [{"kind": "ConfigMap", "name": "sample", "uid": "object-uid"}])
            self.assertEqual(len(records[0]["sessions"]), 2)
            self.assertIsNone(records[0]["pending"])


if __name__ == "__main__":
    unittest.main()
