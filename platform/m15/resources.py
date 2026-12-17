"""Run-scoped resources for the M15 tracing fixture."""
from pathlib import Path
import re


def resources(name, *, fixture_code=None, collector_code=None):
    if not isinstance(name, str) or not re.fullmatch(r"m15-[0-9a-f]{16}", name):
        raise ValueError("invalid M15 run name")
    directory = Path(__file__).resolve().parent
    if fixture_code is None:
        fixture_code = (directory / "fixture.py").read_text()
    if collector_code is None:
        collector_code = (directory / "collector.py").read_text()

    labels = {"m15-run": name}
    url = f"http://{name}.kagent.svc.cluster.local"

    def obj(api, kind, spec=None, **extra):
        result = {"apiVersion": api, "kind": kind,
                  "metadata": {"name": name, "namespace": "kagent", "labels": labels.copy()}}
        if spec is not None:
            result["spec"] = spec
        result.update(extra)
        return result

    def container(script, port):
        return {"name": script, "image": "python:3.12.10-alpine",
                "command": ["python3", "-u", f"/fixture/{script}.py"],
                "ports": [{"containerPort": port}],
                "readinessProbe": {"httpGet": {"path": "/ready", "port": port}, "periodSeconds": 2},
                "volumeMounts": [{"name": "scripts", "mountPath": "/fixture", "readOnly": True}]}

    env = {
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{url}:4318/v1/traces",
        "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": "http/protobuf",
        "OTEL_TRACES_EXPORTER": "otlp",
        "OTEL_BSP_SCHEDULE_DELAY": "200",
    }
    return [
        obj("v1", "ConfigMap", data={"fixture.py": fixture_code, "collector.py": collector_code}),
        obj("v1", "Secret", type="Opaque", stringData={"OPENAI_API_KEY": "synthetic-only"}),
        obj("v1", "Service", {"selector": labels.copy(), "ports": [
            {"name": "fixture", "port": 8080, "targetPort": 8080},
            {"name": "otlp", "port": 4318, "targetPort": 4318}]}),
        obj("apps/v1", "Deployment", {
            "replicas": 1, "selector": {"matchLabels": labels.copy()},
            "template": {"metadata": {"labels": labels.copy()}, "spec": {
                "containers": [container("fixture", 8080), container("collector", 4318)],
                "volumes": [{"name": "scripts", "configMap": {"name": name}}]}}}),
        obj("api.kagent.dev/v1alpha3", "ModelConfig", {
            "provider": "OpenAI", "model": "synthetic", "apiKeySecret": name,
            "apiKeySecretKey": "OPENAI_API_KEY", "openAI": {"baseUrl": f"{url}:8080/v1"}}),
        obj("api.kagent.dev/v1alpha3", "RemoteMCPServer", {
            "description": "Synthetic release lookup", "url": f"{url}:8080/mcp",
            "protocol": "STREAMABLE_HTTP"}),
        obj("api.kagent.dev/v1alpha3", "Harness", {
            "kagent": {}, "substrate": {"snapshotPolicy": {"location": "s3://ate-snapshots/kagent/"},
                                          "workerPoolRef": {"name": "kagent-default"}},
            "env": [{"name": key, "value": value} for key, value in env.items()]}),
        obj("api.kagent.dev/v1alpha3", "Agent", {
            "harnessRef": {"name": name},
            "template": {"inline": {
                "description": "Review a synthetic release",
                "modelConfig": {"name": name},
                "systemPrompt": "Look up the requested release.",
                "tools": [{"mcp": {"server": {"kind": "RemoteMCPServer", "name": name},
                                   "tools": ["lookup_release"]}}]}}}),
    ]
