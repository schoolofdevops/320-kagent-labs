#!/usr/bin/env python3
"""Manage an isolated M17 fixture on the anchored kind cluster.

Run ``python3 -B platform/m17/cluster.py {create,release,cleanup} EVIDENCE
--anchor /path/to/m12/target.json`` with KUBECONFIG set to one file.
Create requires an empty, user-owned evidence directory. Keep journal.json:
cleanup uses its pre-create intent to recover an interrupted create. Release
removes only the four fixture Pods; cleanup removes the owned namespace.
An exclusive .m17-claim reserves the directory even if setup fails before the
journal is written; use a fresh empty directory for another create.
``connect(Path(evidence), Path(anchor))`` returns a namespaced kubectl prefix
and namespace after live cluster and namespace ownership checks.
"""
import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

PODS = ("checkout-actor", "checkout-tool", "payments-actor", "payments-tool")
RESOURCE_TYPES = {("v1", "Pod"), ("v1", "ConfigMap"), ("v1", "Service"),
                  ("v1", "ServiceAccount"), ("rbac.authorization.k8s.io/v1", "Role"),
                  ("rbac.authorization.k8s.io/v1", "RoleBinding"),
                  ("networking.k8s.io/v1", "NetworkPolicy")}


def _command(args, data=None, timeout=60):
    return subprocess.run(args, input=data, text=True, capture_output=True,
                          check=True, timeout=timeout).stdout


def _base(anchor):
    target = json.loads(Path(anchor).read_text())
    context = target["context"]
    if not re.fullmatch(r"kind-[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", context):
        raise ValueError("anchor context must identify a kind cluster")
    config = os.environ.get("KUBECONFIG", "")
    if not config or os.pathsep in config:
        raise ValueError("KUBECONFIG must name one file")
    config = str(Path(config).resolve(strict=True))
    base = ["kubectl", "--kubeconfig", config, "--context", context]
    if _command(["kubectl", "--kubeconfig", config, "config", "current-context"]).strip() != context:
        raise ValueError("current context does not match anchor")
    version = json.loads(_command(["kubectl", "version", "--client", "-o", "json"]))
    if version["clientVersion"]["gitVersion"] != "v1.35.0":
        raise ValueError("unexpected kubectl version")
    uid = _command(base + ["get", "namespace", "kube-system", "-o",
                           "jsonpath={.metadata.uid}"]).strip()
    if not uid or uid != target["clusterUID"]:
        raise ValueError("cluster UID mismatch")
    return base


def _get_namespace(base, namespace):
    raw = _command(base + ["get", "namespace", namespace, "-o", "json",
                           "--ignore-not-found"])
    return json.loads(raw) if raw.strip() else None


def _journal(evidence, anchor):
    evidence, anchor = Path(evidence), Path(anchor)
    journal = json.loads((evidence / "journal.json").read_text())
    target = json.loads(anchor.read_text())
    namespace = journal.get("namespace", "")
    if (not re.fullmatch(r"m17-[0-9a-f]{16}", namespace)
            or journal.get("context") != target.get("context")
            or not journal.get("clusterUID")
            or journal["clusterUID"] != target.get("clusterUID")
            or not isinstance(journal.get("owner"), str) or not journal["owner"]):
        raise ValueError("journal target mismatch")
    return journal


def _owned(metadata, journal, allow_missing_uid=False):
    uid = metadata.get("uid")
    if (not uid or not isinstance(uid, str)
            or metadata.get("annotations", {}).get("m17.owner") != journal["owner"]
            or (journal.get("uid") != uid and not (allow_missing_uid and not journal.get("uid")))):
        raise ValueError("namespace ownership mismatch")
    return uid


def connect(evidence, anchor):
    journal = _journal(evidence, anchor)
    namespace = journal["namespace"]
    base = _base(anchor)
    obj = _get_namespace(base, namespace)
    _owned((obj or {}).get("metadata", {}), journal)
    return base + ["-n", namespace], namespace


def _save(evidence, journal):
    """Atomically persist intent before an API request and UID before deletion."""
    path = Path(evidence)
    fd, temp = tempfile.mkstemp(prefix=".journal-", dir=path)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(journal, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path / "journal.json")
        directory = os.open(path, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def create(evidence, anchor):
    evidence = Path(evidence)
    if evidence.is_symlink():
        raise ValueError("evidence directory must not be a symlink")
    fd = os.open(evidence, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_uid != os.getuid() or os.listdir(fd):
            raise ValueError("evidence must be an empty user-owned directory")
        try:
            claim = os.open(".m17-claim", os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                            0o600, dir_fd=fd)
        except FileExistsError as exc:
            raise ValueError("evidence directory is already claimed") from exc
        try:
            os.fsync(claim)
        finally:
            os.close(claim)
        os.fsync(fd)
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
    evidence = evidence.resolve(strict=True)
    anchor = Path(anchor)
    target = json.loads(anchor.read_text())
    base = _base(anchor)
    namespace = "m17-" + secrets.token_hex(8)
    owner = secrets.token_hex(16)
    journal = {"namespace": namespace, "owner": owner, "uid": None,
               "context": target["context"], "clusterUID": target["clusterUID"]}
    _save(evidence, journal)
    obj = {"apiVersion": "v1", "kind": "Namespace", "metadata": {
        "name": namespace, "annotations": {"m17.owner": owner}}}
    response = json.loads(_command(base + ["create", "-f", "-", "-o", "json"], json.dumps(obj)))
    metadata = response.get("metadata", {})
    if metadata.get("name") != namespace:
        raise ValueError("namespace create response name mismatch")
    journal["uid"] = _owned(metadata, journal, allow_missing_uid=True)
    _save(evidence, journal)
    from resources import objects
    scoped = base + ["-n", namespace]
    for obj in objects(namespace, owner):
        metadata = obj.get("metadata", {})
        if ((obj.get("apiVersion"), obj.get("kind")) not in RESOURCE_TYPES
                or metadata.get("namespace") != namespace
                or metadata.get("annotations", {}).get("m17.owner") != owner):
            raise ValueError("resource outside owned namespace or missing ownership marker")
        _command(scoped + ["create", "-f", "-", "-o", "json"], json.dumps(obj))
    for name in PODS:
        _command(scoped + ["wait", "--for=condition=Ready", "pod/" + name,
                           "--timeout=180s"], timeout=210)
    return namespace


def _delete(base, path, uid):
    options = {"apiVersion": "v1", "kind": "DeleteOptions",
               "preconditions": {"uid": uid}}
    _command(base + ["delete", "--raw", path, "-f", "-"], json.dumps(options))


def release(evidence, anchor):
    journal = _journal(evidence, anchor)
    scoped, namespace = connect(evidence, anchor)
    found = []
    for name in PODS:
        raw = _command(scoped + ["get", "pod", name, "-o", "json", "--ignore-not-found"])
        if not raw.strip():
            continue
        metadata = json.loads(raw).get("metadata", {})
        uid = metadata.get("uid")
        if (metadata.get("name") != name or metadata.get("namespace") != namespace
                or metadata.get("annotations", {}).get("m17.owner") != journal["owner"]
                or not isinstance(uid, str) or not uid):
            raise ValueError("pod ownership mismatch: " + name)
        found.append((name, uid))
    for name, uid in found:
        _delete(scoped, "/api/v1/namespaces/" + namespace + "/pods/" + name, uid)
        _command(scoped + ["wait", "--for=delete", "pod/" + name,
                           "--timeout=180s"], timeout=210)
        if _command(scoped + ["get", "pod", name, "-o", "json", "--ignore-not-found"]).strip():
            raise ValueError("pod still exists: " + name)


def cleanup(evidence, anchor):
    journal = _journal(evidence, anchor)
    base = _base(anchor)
    namespace = journal["namespace"]
    obj = _get_namespace(base, namespace)
    if obj is None:
        return
    uid = _owned(obj.get("metadata", {}), journal, allow_missing_uid=True)
    if not journal.get("uid"):
        journal["uid"] = uid
        _save(evidence, journal)
    _delete(base, "/api/v1/namespaces/" + namespace, uid)
    _command(base + ["wait", "--for=delete", "namespace/" + namespace,
                     "--timeout=180s"], timeout=210)
    if _get_namespace(base, namespace) is not None:
        raise ValueError("namespace still exists")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("create", "release", "cleanup"))
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--anchor", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.operation == "create":
        print(create(args.evidence, args.anchor))
    elif args.operation == "release":
        release(args.evidence, args.anchor)
    else:
        cleanup(args.evidence, args.anchor)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
        print("M17 cluster: " + str(exc), file=sys.stderr)
        sys.exit(1)
