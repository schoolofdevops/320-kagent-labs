"""M8 managed fixture and exact task-result validation."""
import json
from http.server import ThreadingHTTPServer

from messages_fixture import Handler, PATCH


def fixture_server(port):
    return ThreadingHTTPServer(("0.0.0.0", port), Handler)


def delete_options(obj, name, uid):
    meta = obj["metadata"]
    if (meta.get("name") != name or meta.get("namespace") != "kagent"
            or meta.get("uid") != uid or meta.get("labels", {}).get("m8-run") != name):
        raise ValueError("object identity changed; refuse cleanup")
    return {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": uid}}


def extract(result, session):
    try:
        task = result["task"]
        parts = [p for a in task["artifacts"] for p in a["parts"]]
        if (task["contextId"] != session or task["status"]["state"] != "TASK_STATE_COMPLETED"
                or len(parts) != 1 or parts[0] != {"text": PATCH}):
            raise ValueError("task did not return exactly the pinned diff")
        return PATCH
    except (KeyError, TypeError) as exc:
        raise ValueError("invalid task response") from exc


def resources(name, image, code):
    meta = {"name": name, "namespace": "kagent", "labels": {"m8-run": name}}
    def obj(api, kind, spec=None, **fields):
        result = {"apiVersion": api, "kind": kind, "metadata": meta.copy()}
        if spec is not None:
            result["spec"] = spec
        result.update(fields)
        return result
    labels = {"m8-run": name}
    return [
        obj("v1", "ConfigMap", data={"messages_fixture.py": code}),
        obj("v1", "Secret", type="Opaque", stringData={"ANTHROPIC_API_KEY": "synthetic-not-a-secret"}),
        obj("v1", "Service", {"selector": labels, "ports": [{"port": 8080, "targetPort": 8080}]}),
        obj("apps/v1", "Deployment", {
            "replicas": 1, "selector": {"matchLabels": labels},
            "template": {"metadata": {"labels": labels}, "spec": {"containers": [{
                "name": "fixture", "image": image,
                "command": ["python3", "-c", "import sys;sys.path.insert(0,'/fixture');"
                            "from http.server import ThreadingHTTPServer;"
                            "from messages_fixture import Handler;"
                            "ThreadingHTTPServer(('0.0.0.0',8080),Handler).serve_forever()"],
                "ports": [{"containerPort": 8080}],
                "volumeMounts": [{"name": "fixture", "mountPath": "/fixture", "readOnly": True}]}],
                "volumes": [{"name": "fixture", "configMap": {"name": name}}]}}}),
        obj("api.kagent.dev/v1alpha3", "ModelConfig", {
            "provider": "Anthropic", "model": "claude-sonnet-4-5",
            "apiKeySecret": name, "apiKeySecretKey": "ANTHROPIC_API_KEY",
            "anthropic": {"baseUrl": f"http://{name}.kagent.svc.cluster.local:8080"}}),
        obj("api.kagent.dev/v1alpha3", "Agent", {
            "harnessRef": {"name": "claude-default"},
            "template": {"inline": {"description": "M8 deterministic patch response",
                                     "modelConfig": {"name": name},
                                     "systemPrompt": "Return the requested diff exactly."}}}),
    ]
