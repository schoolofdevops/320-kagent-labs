"""Run-scoped kagent delegation resources; fixture infrastructure is separate."""
import re


def resources(run, code=""):
    if not re.fullmatch(r"m13-[0-9a-f]{16}", run):
        raise ValueError("invalid run name")
    def meta(suffix):
        return {"name": f"{run}-{suffix}", "namespace": "kagent",
                "labels": {"m13-run": run}}
    def obj(api, kind, name, spec=None, **extra):
        item = {"apiVersion": api, "kind": kind, "metadata": meta(name)}
        if spec is not None:
            item["spec"] = spec
        item.update(extra)
        return item
    def mcp(which):
        return {"mcp": {"server": {"kind": "RemoteMCPServer", "name": f"{run}-{which}"},
                        "tools": ["lookup_release"]}}
    fixture_name = f"{run}-fixture"
    labels = {"m13-run": run}
    url = f"http://{fixture_name}.kagent.svc.cluster.local:8080"
    servers = [obj("api.kagent.dev/v1alpha3", "RemoteMCPServer", who, {
        "description": f"Synthetic {who} grant", "url": url + "/mcp",
        "protocol": "STREAMABLE_HTTP",
        "headersFrom": [{"name": "X-Review-Principal", "value": who}]})
        for who in ("parent", "remote")]
    return [
        obj("v1", "ConfigMap", "fixture", data={"fixture.py": code}),
        obj("v1", "Secret", "model", type="Opaque", stringData={"OPENAI_API_KEY": "synthetic-only"}),
        obj("v1", "Service", "fixture", {"selector": labels, "ports": [{"port": 8080}]}),
        obj("apps/v1", "Deployment", "fixture", {
            "replicas": 1, "selector": {"matchLabels": labels},
            "template": {"metadata": {"labels": labels}, "spec": {"containers": [{
                "name": "fixture", "image": "python:3.12.10-alpine",
                "command": ["python3", "-u", "/fixture/fixture.py"],
                "readinessProbe": {"httpGet": {"path": "/ready", "port": 8080}, "periodSeconds": 2},
                "volumeMounts": [{"name": "fixture", "mountPath": "/fixture", "readOnly": True}]}],
                "volumes": [{"name": "fixture", "configMap": {"name": fixture_name}}]}}}),
        obj("api.kagent.dev/v1alpha3", "ModelConfig", "model", {
            "provider": "OpenAI", "model": "synthetic", "apiKeySecret": f"{run}-model",
            "apiKeySecretKey": "OPENAI_API_KEY", "openAI": {"baseUrl": url + "/v1"}}),
        *servers,
        {"apiVersion": "api.kagent.dev/v1alpha3", "kind": "AgentTemplate",
         "metadata": meta("reviewer"),
         "spec": {"description": "Review a release",
                  "modelConfig": {"name": f"{run}-model"},
                  "systemPrompt": "Look up the requested release.",
                  "tools": [mcp("parent")]}},
        {"apiVersion": "api.kagent.dev/v1alpha3", "kind": "Agent",
         "metadata": meta("parent"),
         "spec": {"harnessRef": {"name": "kagent-default"},
                  "template": {"inline": {
                      "description": "Delegate a release review",
                      "modelConfig": {"name": f"{run}-model"},
                      "systemPrompt": "Delegate the release review to reviewer.",
                      "tools": [{"subAgent": {
                          "name": "reviewer", "description": "Review a release",
                          "templateRef": {"name": f"{run}-reviewer"}}}]}}}},
        obj("api.kagent.dev/v1alpha3", "Agent", "remote", {
            "harnessRef": {"name": "kagent-default"},
            "template": {"inline": {
                "description": "Separate release reviewer", "modelConfig": {"name": f"{run}-model"},
                "systemPrompt": "Look up the requested release.", "tools": [mcp("remote")]}}}),
    ]
