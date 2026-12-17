"""M10 resources and managed-task validation."""


def resources(name, image, code):
    meta = {"name": name, "namespace": "kagent", "labels": {"m10-run": name}}
    def obj(api, kind, spec=None, **fields):
        result = {"apiVersion": api, "kind": kind, "metadata": meta.copy()}
        if spec is not None:
            result["spec"] = spec
        result.update(fields)
        return result
    labels = {"m10-run": name}
    return [
        obj("v1", "ConfigMap", data={"gateway.py": code}),
        obj("v1", "Secret", type="Opaque", stringData={"ANTHROPIC_API_KEY": "m10-synthetic-key"}),
        obj("v1", "Service", {"selector": labels, "ports": [{"port": 8080, "targetPort": 8080}]}),
        obj("apps/v1", "Deployment", {
            "replicas": 1, "selector": {"matchLabels": labels},
            "template": {"metadata": {"labels": labels}, "spec": {"containers": [{
                "name": "fixture", "image": image, "command": ["python3", "-u", "/fixture/gateway.py"],
                "ports": [{"containerPort": 8080}],
                "readinessProbe": {"httpGet": {"path": "/ready", "port": 8080}, "periodSeconds": 2},
                "volumeMounts": [{"name": "fixture", "mountPath": "/fixture", "readOnly": True}]}],
                "volumes": [{"name": "fixture", "configMap": {"name": name}}]}}}),
        obj("api.kagent.dev/v1alpha3", "ModelConfig", {
            "provider": "Anthropic", "model": "claude-sonnet-4-5", "apiKeySecret": name,
            "apiKeySecretKey": "ANTHROPIC_API_KEY",
            "anthropic": {"baseUrl": f"http://{name}.kagent.svc.cluster.local:8080"}}),
        obj("api.kagent.dev/v1alpha3", "Agent", {
            "harnessRef": {"name": "claude-default"},
            "template": {"inline": {"description": "M10 synthetic gateway",
                                    "modelConfig": {"name": name},
                                    "systemPrompt": "Return the response."}}}),
    ]


def extract(result, session):
    try:
        task = result["task"]
        parts = [part for artifact in task["artifacts"] for part in artifact["parts"]]
        if (task["contextId"] != session or task["status"]["state"] != "TASK_STATE_COMPLETED"
                or parts != [{"text": "Synthetic response"}]):
            raise ValueError("unexpected managed task result")
        return "Synthetic response"
    except (KeyError, TypeError) as exc:
        raise ValueError("invalid task response") from exc


def delete_options(obj, name, uid):
    meta = obj["metadata"]
    if (meta.get("name") != name or meta.get("namespace") != "kagent"
            or meta.get("uid") != uid or meta.get("labels", {}).get("m10-run") != name):
        raise ValueError("object identity changed; refuse cleanup")
    return {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": uid}}
