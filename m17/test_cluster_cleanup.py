"""Offline tests for the M17 cluster fixture."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
import types
import threading
from concurrent.futures import ThreadPoolExecutor

FILE = Path(__file__).resolve().parents[1] / "platform/m17/cluster.py"

def load():
    spec = importlib.util.spec_from_file_location("m17_cluster", FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeCluster:
    def __init__(self):
        self.namespace = None
        self.objects = {}
        self.deleted = []
        self.fail_namespace_reply = False
        self.fail_create = False
        self.calls = []
        self.before_create = None

    def __call__(self, args, data=None, timeout=60):
        self.calls.append((args, data))
        if "create" in args:
            obj = json.loads(data)
            if obj["kind"] == "Namespace":
                if self.before_create:
                    self.before_create(obj)
                obj["metadata"]["uid"] = "namespace-uid"
                self.namespace = obj
                if self.fail_namespace_reply:
                    raise RuntimeError("lost reply")
            else:
                if self.fail_create:
                    raise RuntimeError("interrupted")
                obj["metadata"]["uid"] = obj["metadata"]["name"] + "-uid"
                self.objects[(obj["kind"], obj["metadata"]["name"])] = obj
            return json.dumps(obj)
        if "get" in args:
            kind = args[args.index("get") + 1]
            name = args[args.index("get") + 2]
            obj = self.namespace if kind == "namespace" else self.objects.get(("Pod", name))
            return json.dumps(obj) if obj else ""
        if "delete" in args:
            path = args[args.index("--raw") + 1]
            opts = json.loads(data)
            uid = opts["preconditions"]["uid"]
            if "/pods/" in path:
                name = path.rsplit("/", 1)[1]
                obj = self.objects[("Pod", name)]
                assert obj["metadata"]["uid"] == uid
                del self.objects[("Pod", name)]
            else:
                assert self.namespace["metadata"]["uid"] == uid
                self.namespace = None
            self.deleted.append((path, uid))
            return "{}"
        if "wait" in args:
            return ""
        raise AssertionError(args)


class ClusterTests(unittest.TestCase):
    def test_connect_refuses_replaced_namespace(self):
        self.assertTrue(FILE.exists(), "cluster fixture is missing")
        spec = importlib.util.spec_from_file_location("m17_cluster", FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "journal.json").write_text(json.dumps({
                "namespace": "m17-0123456789abcdef",
                "uid": "original", "owner": "secret", "clusterUID": "cluster",
                "context": "kind-example"}))
            anchor = root / "target.json"
            anchor.write_text(json.dumps({"context": "kind-example", "clusterUID": "cluster"}))
            with patch.object(module, "_base", return_value=["kubectl"]), \
                 patch.object(module, "_get_namespace", return_value={
                     "metadata": {"uid": "replacement", "annotations": {"m17.owner": "secret"}}}):
                with self.assertRaises(ValueError):
                    module.connect(root, anchor)

    def setUp(self):
        self.module = load()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.evidence = self.root / "evidence"
        self.evidence.mkdir()
        self.anchor = self.root / "target.json"
        self.anchor.write_text(json.dumps({"context": "kind-example", "clusterUID": "cluster"}))
        self.fake = FakeCluster()
        self.base = patch.object(self.module, "_base", return_value=["kubectl"])
        self.command = patch.object(self.module, "_command", side_effect=self.fake)
        self.base.start()
        self.command.start()
        self.addCleanup(self.base.stop)
        self.addCleanup(self.command.stop)
        def objects(namespace, owner):
            annotation = {"m17.owner": owner}
            for name in ("checkout-actor", "checkout-tool", "payments-actor", "payments-tool"):
                yield {"apiVersion": "v1", "kind": "Pod", "metadata": {
                    "name": name, "namespace": namespace, "annotations": annotation}}
            yield {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {
                "name": "checkout-release", "namespace": namespace, "annotations": annotation}}
        self.resources = patch.dict(sys.modules, {"resources": types.SimpleNamespace(objects=objects)})
        self.resources.start()
        self.addCleanup(self.resources.stop)

    def test_create_release_cleanup_and_rerun(self):
        ns = self.module.create(self.evidence, self.anchor)
        self.assertEqual(ns, self.fake.namespace["metadata"]["name"])
        journal = json.loads((self.evidence / "journal.json").read_text())
        self.assertEqual(journal["uid"], "namespace-uid")
        self.module.release(self.evidence, self.anchor)
        self.assertEqual(list(self.fake.objects), [("ConfigMap", "checkout-release")])
        self.assertEqual(len(self.fake.deleted), 4)
        self.module.release(self.evidence, self.anchor)
        self.module.cleanup(self.evidence, self.anchor)
        self.module.cleanup(self.evidence, self.anchor)
        self.assertEqual(self.fake.deleted[-1], ("/api/v1/namespaces/" + ns, "namespace-uid"))
        self.assertTrue((self.evidence / "journal.json").exists())

    def test_lost_namespace_create_reply_recovered_by_marker(self):
        self.fake.fail_namespace_reply = True
        with self.assertRaises(RuntimeError):
            self.module.create(self.evidence, self.anchor)
        self.assertIsNone(json.loads((self.evidence / "journal.json").read_text()).get("uid"))
        self.module.cleanup(self.evidence, self.anchor)
        self.assertIsNone(self.fake.namespace)
        self.assertEqual(self.fake.deleted[0][1], "namespace-uid")

    def test_partial_resource_create_can_be_cleaned(self):
        self.fake.fail_create = True
        with self.assertRaises(RuntimeError):
            self.module.create(self.evidence, self.anchor)
        self.module.cleanup(self.evidence, self.anchor)
        self.assertIsNone(self.fake.namespace)

    def test_cleanup_refuses_replaced_or_unowned_namespace(self):
        self.module.create(self.evidence, self.anchor)
        self.fake.namespace["metadata"]["uid"] = "other"
        with self.assertRaises(ValueError):
            self.module.cleanup(self.evidence, self.anchor)
        self.assertFalse(self.fake.deleted)

    def test_release_refuses_unowned_pod(self):
        self.module.create(self.evidence, self.anchor)
        self.fake.objects[("Pod", "checkout-actor")]["metadata"]["annotations"] = {}
        with self.assertRaises(ValueError):
            self.module.release(self.evidence, self.anchor)
        self.assertFalse(self.fake.deleted)

    def test_intent_is_durable_before_namespace_create_and_ready_waits(self):
        def verify(obj):
            journal = json.loads((self.evidence / "journal.json").read_text())
            self.assertIsNone(journal["uid"])
            self.assertEqual(obj["metadata"]["annotations"]["m17.owner"], journal["owner"])
            self.assertEqual(obj["metadata"]["name"], journal["namespace"])
        self.fake.before_create = verify
        self.module.create(self.evidence, self.anchor)
        waits = [a for a, _ in self.fake.calls if "--for=condition=Ready" in a]
        self.assertEqual([a[a.index("--for=condition=Ready") + 1] for a in waits],
                         ["pod/" + name for name in self.module.PODS])

    def test_rejects_cluster_scoped_object_from_builder(self):
        def unsafe(namespace, owner):
            yield {"apiVersion": "v1", "kind": "Namespace", "metadata": {
                "name": "default", "namespace": namespace,
                "annotations": {"m17.owner": owner}}}
        with patch.dict(sys.modules, {"resources": types.SimpleNamespace(objects=unsafe)}):
            with self.assertRaises(ValueError):
                self.module.create(self.evidence, self.anchor)
        self.assertEqual(len([a for a, _ in self.fake.calls if "create" in a]), 1)
        self.module.cleanup(self.evidence, self.anchor)

    def test_cleanup_with_lost_reply_refuses_foreign_owner(self):
        self.fake.fail_namespace_reply = True
        with self.assertRaises(RuntimeError):
            self.module.create(self.evidence, self.anchor)
        self.fake.namespace["metadata"]["annotations"]["m17.owner"] = "someone-else"
        with self.assertRaises(ValueError):
            self.module.cleanup(self.evidence, self.anchor)
        self.assertFalse(self.fake.deleted)

    def test_cli_create_prints_namespace_and_cleanup_is_callable(self):
        from contextlib import redirect_stdout
        from io import StringIO
        output = StringIO()
        with redirect_stdout(output):
            self.module.main(["create", str(self.evidence), "--anchor", str(self.anchor)])
        self.assertEqual(output.getvalue().strip(), self.fake.namespace["metadata"]["name"])
        self.module.main(["release", str(self.evidence), "--anchor", str(self.anchor)])
        self.module.main(["cleanup", str(self.evidence), "--anchor", str(self.anchor)])
        self.assertIsNone(self.fake.namespace)

    def test_competing_create_cannot_replace_first_journal(self):
        entered = False
        def interleave(anchor):
            nonlocal entered
            if not entered:
                entered = True
                with self.assertRaises((ValueError, FileExistsError)):
                    self.module.create(self.evidence, self.anchor)
            return ["kubectl"]
        self.base.stop()
        with patch.object(self.module, "_base", side_effect=interleave):
            ns = self.module.create(self.evidence, self.anchor)
        journal = json.loads((self.evidence / "journal.json").read_text())
        self.assertEqual(journal["namespace"], ns)
        self.assertEqual(journal["uid"], "namespace-uid")
        self.assertEqual(len([args for args, _ in self.fake.calls
                              if "create" in args and "-n" not in args]), 1)

    def test_create_rejects_symlink_evidence(self):
        link = self.root / "link"
        link.symlink_to(self.evidence, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.module.create(link, self.anchor)
        self.assertFalse(list(self.evidence.iterdir()))
        self.assertFalse(self.fake.calls)

    def test_both_creates_observe_empty_before_exclusive_claim(self):
        barrier = threading.Barrier(2, timeout=5)
        original_listdir = self.module.os.listdir
        def simultaneous_listdir(fd):
            entries = original_listdir(fd)
            barrier.wait()
            return entries
        def attempt():
            try:
                return self.module.create(self.evidence, self.anchor)
            except ValueError:
                return None
        with patch.object(self.module.os, "listdir", side_effect=simultaneous_listdir):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: attempt(), range(2)))
        self.assertEqual(sum(value is not None for value in results), 1)
        journal = json.loads((self.evidence / "journal.json").read_text())
        self.assertIn(journal["namespace"], results)
        self.assertEqual(journal["uid"], "namespace-uid")
        self.assertEqual(self.fake.namespace["metadata"]["annotations"]["m17.owner"],
                         journal["owner"])


class AnchorTests(unittest.TestCase):
    def test_base_checks_context_pinned_version_and_cluster_uid(self):
        module = load()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config"
            config.write_text("")
            anchor = root / "target.json"
            anchor.write_text(json.dumps({"context": "kind-example", "clusterUID": "expected"}))
            with patch.dict("os.environ", {"KUBECONFIG": str(config)}, clear=True), \
                 patch.object(module, "_command", side_effect=[
                     "kind-example", '{"clientVersion":{"gitVersion":"v1.35.0"}}', "expected"]):
                self.assertEqual(module._base(anchor),
                                 ["kubectl", "--kubeconfig", str(config.resolve()), "--context", "kind-example"])
            for responses in (
                ["kind-other"],
                ["kind-example", '{"clientVersion":{"gitVersion":"v1.34.0"}}'],
                ["kind-example", '{"clientVersion":{"gitVersion":"v1.35.0"}}', "wrong"],
            ):
                with self.subTest(responses=responses), \
                     patch.dict("os.environ", {"KUBECONFIG": str(config)}, clear=True), \
                     patch.object(module, "_command", side_effect=responses):
                    with self.assertRaises(ValueError):
                        module._base(anchor)


if __name__ == "__main__":
    unittest.main()
