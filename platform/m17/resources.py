"""Build the namespaced Kubernetes fixtures for M17."""

from pathlib import Path


def objects(namespace, owner):
    def resource(api_version, kind, name, **fields):
        return {
            "apiVersion": api_version,
            "kind": kind,
            "metadata": {
                "name": name,
                "namespace": namespace,
                "annotations": {"m17.owner": owner},
            },
            **fields,
        }

    scripts = Path(__file__).resolve().parent
    result = [
        resource(
            "v1",
            "ConfigMap",
            "m17-scripts",
            data={name: (scripts / name).read_text(encoding="utf-8") for name in ("policy.py", "workload.py")},
        )
    ]
    for team, release in (("checkout", "checkout-42"), ("payments", "payments-17")):
        result.append(resource("v1", "ConfigMap", f"{team}-release", data={"release": release}))
        for purpose in ("actor", "tool"):
            name = f"{team}-{purpose}"
            result.append(resource("v1", "ServiceAccount", name))
            container = {
                "name": purpose,
                "image": "python:3.12.10-alpine",
                "command": ["sleep", "infinity"] if purpose == "actor" else ["python", "-B", "/app/workload.py", "serve"],
                "env": [{"name": "TEAM", "value": team}, {"name": "NAMESPACE", "value": namespace}],
                "volumeMounts": [{"name": "scripts", "mountPath": "/app"}],
                "resources": {"requests": {"cpu": "10m", "memory": "16Mi"}, "limits": {"memory": "128Mi"}},
                "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
            }
            pod_spec = {
                "serviceAccountName": name,
                "automountServiceAccountToken": purpose == "tool",
                "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001},
                "containers": [container],
                "volumes": [{"name": "scripts", "configMap": {"name": "m17-scripts"}}],
            }
            pod = resource("v1", "Pod", name, spec=pod_spec)
            pod["metadata"]["labels"] = {"app": name}
            if purpose == "tool":
                container["readinessProbe"] = {"httpGet": {"path": "/health", "port": 8080}}
            result.append(pod)
        name = f"{team}-tool"
        result.extend([
            resource("rbac.authorization.k8s.io/v1", "Role", name, rules=[
                {"apiGroups": [""], "resources": ["configmaps"], "resourceNames": [f"{team}-release"], "verbs": ["get"]}
            ]),
            resource("rbac.authorization.k8s.io/v1", "RoleBinding", name,
                     roleRef={"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": name},
                     subjects=[{"kind": "ServiceAccount", "name": name, "namespace": namespace}]),
            resource("v1", "Service", name, spec={
                "selector": {"app": name}, "ports": [{"port": 8080, "targetPort": 8080}]
            }),
        ])
    return result
