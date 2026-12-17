"""Create and remove only a uniquely named M9 namespace."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
STATE = HERE / ".m9-state.json"
IMAGE = "docker.io/library/python@sha256:cacea6413405af7efdaae645a67f890109dc8a3b5f138162491a2e56e87306a8"


def same_uid(obj, expected):
    return obj.get("metadata", {}).get("uid") == expected


def valid_context(context):
    return bool(re.fullmatch(r"kind-agenthub-(?:m2-)?[a-z0-9]+", context))


def valid_state(data):
    return (isinstance(data, dict)
            and bool(re.fullmatch(r"m9-[0-9a-f]{12}", data.get("namespace", "")))
            and bool(data.get("uid")) and bool(data.get("cluster_uid"))
            and valid_context(data.get("context", "")))


def same_cluster(a, b, uid_a, uid_b):
    return (bool(uid_a) and uid_a == uid_b and
            all(a.get(key) and a.get(key) == b.get(key)
                for key in ("server", "certificate-authority-data")))


def checked_run(args, **kwargs):
    return subprocess.run(args, text=True, check=True, timeout=210, **kwargs)


def verify_cluster():
    kubeconfig = os.environ.get("KUBECONFIG", "")
    context = os.environ.get("M9_CONTEXT", "")
    if (not valid_context(context) or os.pathsep in kubeconfig or
            not kubeconfig or Path(kubeconfig).name != "kubeconfig" or
            not Path(kubeconfig).is_file()):
        raise SystemExit("Select the dedicated Module 2 kubeconfig and kind context.")
    base = ["kubectl", "--kubeconfig", kubeconfig]
    current = checked_run(base + ["config", "current-context"], capture_output=True).stdout.strip()
    if current != context:
        raise SystemExit("Selected kubeconfig context does not match M9_CONTEXT.")
    generated = checked_run(["kind", "get", "kubeconfig", "--name", context[5:]],
                            capture_output=True).stdout
    with tempfile.NamedTemporaryFile(mode="w") as tmp:
        tmp.write(generated)
        tmp.flush()
        other = ["kubectl", "--kubeconfig", tmp.name]
        def cluster_info(cmd):
            result = checked_run(cmd + ["config", "view", "--raw", "--minify", "-o", "json"],
                                 capture_output=True)
            return json.loads(result.stdout)["clusters"][0]["cluster"]
        def cluster_uid(cmd):
            result = checked_run(cmd + ["get", "namespace", "kube-system", "-o", "json"],
                                 capture_output=True)
            return json.loads(result.stdout)["metadata"]["uid"]
        uid = cluster_uid(base)
        if not same_cluster(cluster_info(base), cluster_info(other), uid, cluster_uid(other)):
            raise SystemExit("Kubeconfig does not match the live kind cluster.")
        return uid


def objects(namespace):
    def pod(name, account, command, config):
        return {"apiVersion": "v1", "kind": "Pod", "metadata": {
            "name": name, "namespace": namespace, "labels": {"app": name}},
            "spec": {"serviceAccountName": account, "automountServiceAccountToken": False,
                     "securityContext": {"runAsNonRoot": True, "runAsUser": 10001,
                                         "runAsGroup": 10001},
                     "containers": [{"name": name, "image": IMAGE, "command": command,
                                     "securityContext": {"allowPrivilegeEscalation": False,
                                                         "capabilities": {"drop": ["ALL"]}},
                                     "volumeMounts": [{"name": "code", "mountPath": "/lab",
                                                       "readOnly": True}]}],
                     "volumes": [{"name": "code", "configMap": {"name": config}}]}}

    return [
        *[{"apiVersion": "v1", "kind": "ServiceAccount",
           "metadata": {"name": name, "namespace": namespace},
           "automountServiceAccountToken": False} for name in ("workspace", "lookup")],
        *[{"apiVersion": "v1", "kind": "ConfigMap",
           "metadata": {"name": name, "namespace": namespace}, "data": data}
          for name, data in (
              ("workspace-code", {"client.py": (HERE / "client.py").read_text(),
                                  "release-note.txt": "Review release alpha\n"}),
              ("lookup-code", {"service.py": (HERE / "service.py").read_text()}))],
        pod("workspace", "workspace", ["python3", "-c", "import time; time.sleep(86400)"],
            "workspace-code"),
        pod("lookup", "lookup", ["python3", "/lab/service.py"], "lookup-code"),
        {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "lookup",
         "namespace": namespace}, "spec": {"selector": {"app": "lookup"},
                                            "ports": [{"port": 8080, "targetPort": 8080}]}}
    ]


def kubectl(*args, data=None, capture=False):
    kubeconfig = os.environ.get("KUBECONFIG", "")
    context = os.environ.get("M9_CONTEXT", "")
    if not kubeconfig or not valid_context(context):
        raise SystemExit("Set KUBECONFIG and M9_CONTEXT to the Module 2 private cluster.")
    return checked_run(["kubectl", "--kubeconfig", kubeconfig, "--context", context, *args],
                       input=data, capture_output=capture)


def setup():
    if STATE.exists():
        raise SystemExit("M9 state exists; reset it first.")
    cluster_uid = verify_cluster()
    name = "m9-" + uuid.uuid4().hex[:12]
    ns = {"apiVersion": "v1", "kind": "Namespace", "metadata": {
        "name": name, "labels": {"agenthub.schoolofdevops.com/m9-owner": name}}}
    result = kubectl("create", "-f", "-", "-o", "json", data=json.dumps(ns), capture=True)
    created = json.loads(result.stdout)
    STATE.write_text(json.dumps({"namespace": name, "uid": created["metadata"]["uid"],
                                 "cluster_uid": cluster_uid,
                                 "context": os.environ["M9_CONTEXT"]}))
    print("Created namespace", name, flush=True)
    for obj in objects(name):
        kubectl("create", "-f", "-", data=json.dumps(obj))
    kubectl("-n", name, "wait", "--for=condition=Ready", "pod/workspace", "pod/lookup",
            "--timeout=180s")


def state():
    data = json.loads(STATE.read_text())
    if not valid_state(data):
        raise SystemExit("Invalid M9 state; refusing access.")
    if data["context"] != os.environ.get("M9_CONTEXT"):
        raise SystemExit("Context differs from the one that created the namespace.")
    return data


def reset():
    data = state()
    if verify_cluster() != data["cluster_uid"]:
        raise SystemExit("Cluster UID changed; refusing cleanup.")
    result = kubectl("get", "namespace", data["namespace"], "--ignore-not-found", "-o", "json",
                     capture=True).stdout.strip()
    if not result:
        STATE.unlink()
        print("Namespace already absent:", data["namespace"])
        return
    current = json.loads(result)
    if not same_uid(current, data["uid"]):
        raise SystemExit("Namespace UID changed; refusing cleanup.")
    if current.get("metadata", {}).get("labels", {}).get("agenthub.schoolofdevops.com/m9-owner") != data["namespace"]:
        raise SystemExit("Namespace owner label missing; refusing cleanup.")
    options = {"apiVersion": "v1", "kind": "DeleteOptions",
               "preconditions": {"uid": data["uid"]}}
    kubectl("delete", "--raw", "/api/v1/namespaces/" + data["namespace"],
            "-f", "-", data=json.dumps(options), capture=True)
    kubectl("wait", "--for=delete", "namespace/" + data["namespace"], "--timeout=180s")
    STATE.unlink()
    print("Removed namespace", data["namespace"])


if __name__ == "__main__":
    if sys.argv[1:] == ["setup"]:
        setup()
    elif sys.argv[1:] == ["reset"]:
        reset()
    elif sys.argv[1:] == ["namespace"]:
        print(state()["namespace"])
    else:
        raise SystemExit("Usage: python3 fixture.py setup|namespace|reset")
