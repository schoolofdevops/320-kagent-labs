"""Resource definitions and guards for the isolated M12 managed run."""
import re
import json

URI = "https://kagent.dev/extensions/hitl/v1"


def definitive_not_found(returncode, stderr):
    return returncode != 0 and bool(re.search(
        r"(?m)^(?:Error: (?:get Session: )?)?rpc error: code = NotFound desc = .+$", stderr))


def send_request(session, message_id):
    return {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {
        "message": {"messageId": message_id, "contextId": session, "role": "ROLE_USER",
                    "parts": [{"text": "Review release 42. The release environment is missing."}]},
        "configuration": {"blocking": True}}}


def resources(name, code):
    meta = {"name": name, "namespace": "kagent", "labels": {"m12-run": name}}
    def obj(api, kind, spec=None, **fields):
        result = {"apiVersion": api, "kind": kind, "metadata": meta.copy()}
        if spec is not None:
            result["spec"] = spec
        result.update(fields)
        return result
    labels = {"m12-run": name}
    return [
        obj("v1", "ConfigMap", data={"fixture.py": code}),
        obj("v1", "Secret", type="Opaque", stringData={"OPENAI_API_KEY": "synthetic-only"}),
        obj("v1", "Service", {"selector": labels, "ports": [{"port": 8080}]}),
        obj("apps/v1", "Deployment", {
            "replicas": 1, "selector": {"matchLabels": labels},
            "template": {"metadata": {"labels": labels}, "spec": {"containers": [{
                "name": "fixture", "image": "python:3.12.10-alpine",
                "command": ["python3", "-u", "/fixture/fixture.py"],
                "readinessProbe": {"httpGet": {"path": "/ready", "port": 8080}, "periodSeconds": 2},
                "volumeMounts": [{"name": "fixture", "mountPath": "/fixture", "readOnly": True}]}],
                "volumes": [{"name": "fixture", "configMap": {"name": name}}]}}}),
        obj("api.kagent.dev/v1alpha3", "ModelConfig", {
            "provider": "OpenAI", "model": "synthetic", "apiKeySecret": name,
            "apiKeySecretKey": "OPENAI_API_KEY",
            "openAI": {"baseUrl": f"http://{name}.kagent.svc.cluster.local:8080/v1"}}),
        obj("api.kagent.dev/v1alpha3", "Agent", {
            "harnessRef": {"name": "kagent-default"},
            "template": {"inline": {"description": "M12 synthetic ask-user",
                                    "modelConfig": {"name": name},
                                    "systemPrompt": "Ask for the missing release environment."}}}),
    ]


def paused(task, session):
    try:
        status = task["status"]
        message = status["message"]
        hitl = message["metadata"][URI]
        if (not task["id"] or task["contextId"] != session
                or status["state"] != "TASK_STATE_INPUT_REQUIRED"
                or URI not in message["extensions"]
                or hitl["type"] != "ask_user_request"
                or not hitl["id"] or not hitl["questions"]):
            raise ValueError("unexpected paused task")
        return {"task_id": task["id"], "context_id": session,
                "question_id": hitl["id"], "questions": hitl["questions"]}
    except (KeyError, TypeError) as exc:
        raise ValueError("invalid paused task") from exc


def completed(task, task_id, session):
    texts = [part.get("text", "") for artifact in task.get("artifacts", [])
             for part in artifact.get("parts", [])]
    valid = False
    for text in texts:
        if not isinstance(text, str) or not text.startswith("Release environment: "):
            continue
        try:
            valid = json.loads(text[len("Release environment: "):]) == [
                {"answer": ["staging"], "question": "Which release environment?"}]
        except (ValueError, TypeError):
            continue
        if valid:
            break
    if (task.get("id") != task_id or task.get("contextId") != session
            or task.get("status", {}).get("state") != "TASK_STATE_COMPLETED"
            or not valid):
        raise ValueError("completed task or staging result mismatch")


def validate_recovery(target, session, cluster_uid, agent_uid):
    name = target.get("run", "")
    if (not re.fullmatch(r"m12-[0-9a-f]{16}", name)
            or not re.fullmatch(r"kind-[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", target.get("context", ""))
            or target.get("user") != name + "@example.invalid"
            or not cluster_uid or target.get("clusterUID") != cluster_uid
            or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", session.get("id", ""))
            or session.get("agent", {}).get("uid") != agent_uid
            or session["agent"].get("ref") != {"name": name, "namespace": "kagent"}):
        raise ValueError("recovery identity mismatch")


def validate_deletion(receipt, session_id):
    if receipt.get("id") != session_id or receipt.get("state") != "RUNTIME_STATE_DELETED":
        raise ValueError("session deletion receipt mismatch")


def verify_events(events):
    expected = [{"outcome": "denied", "method": "invalid"},
                {"outcome": "forwarded", "method": "SendMessage"},
                {"outcome": "forwarded", "method": "SendMessage"},
                {"outcome": "forwarded", "method": "GetTask"}]
    if events != expected:
        raise ValueError("unexpected scope event count or order")


def delete_options(obj, name, uid):
    meta = obj["metadata"]
    if (meta.get("name") != name or meta.get("namespace") != "kagent"
            or meta.get("uid") != uid or meta.get("labels", {}).get("m12-run") != name):
        raise ValueError("object identity changed; refuse cleanup")
    return {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": uid}}
