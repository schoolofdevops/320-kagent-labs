#!/usr/bin/env python3
"""Check the M2 tools and selected kind cluster without exposing credentials."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


def safe_environment(source):
    result = {"HOME": source["HOME"], "PATH": source["PATH"], "TERM": "dumb",
              "LANG": "C.UTF-8", "KIND_EXPERIMENTAL_PROVIDER": "docker"}
    for key in ("DOCKER_HOST", "DOCKER_CONTEXT"):
        if key in source:
            result[key] = source[key]
    return result


def main():
    if len(sys.argv) != 4:
        raise ValueError("provide work directory, cluster name and kubeconfig")
    work, cluster, config = sys.argv[1:]
    if not re.fullmatch(r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", cluster):
        raise ValueError("invalid cluster name")
    if not Path(config).is_file() or shutil.which("kubectl-ate") != str(Path(work) / "kubectl-ate"):
        raise ValueError("restore M2 kubeconfig and M5 plugin")
    env = safe_environment(os.environ)
    def run(*args):
        return subprocess.run(args, env=env, text=True, capture_output=True, check=True, timeout=60).stdout.strip()
    for tool in ("docker", "kind", "python3", "kagent", "kubectl", "kubectl-ate", "jq"):
        if not shutil.which(tool):
            raise ValueError(f"required tool missing: {tool}")
    context = "kind-" + cluster
    if run("kubectl", "--kubeconfig", config, "config", "current-context") != context:
        raise ValueError("kubeconfig context mismatch")
    run("docker", "version", "--format", "{{.Server.Version}}")
    if json.loads(run("kagent", "version")).get("kagent_version") != "1.0.2":
        raise ValueError("unexpected kagent CLI version")
    if json.loads(run("kubectl", "version", "--client", "-o", "json"))["clientVersion"]["gitVersion"] != "v1.35.0":
        raise ValueError("unexpected kubectl version")
    if not run("kubectl-ate", "--version").startswith("kubectl-ate version v1.0.0 "):
        raise ValueError("unexpected kubectl-ate version")
    if cluster not in run("kind", "get", "clusters").splitlines():
        raise ValueError("kind cluster not found")
    base = ("kubectl", "--kubeconfig", config, "--context", context)
    run(*base, "wait", "--for=condition=Ready", "nodes", "--all", "--timeout=5s")
    print(run(*base, "get", "nodes"))
    print("M12 preflight passed")


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        raise SystemExit(f"M12 preflight failed: {exc}")
    except (OSError, KeyError, subprocess.SubprocessError):
        raise SystemExit("M12 preflight failed; check the selected cluster and tools.")
