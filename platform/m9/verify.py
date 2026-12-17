"""Independent assertions against the running fixture."""
import json
import subprocess
import sys

def matches(output, status, is_error):
    lines = [line for line in output.splitlines() if line.startswith("tools/call: ")]
    if len(lines) != 1:
        return False
    fields = dict(part.split("=", 1) for part in lines[0].split(": ", 1)[1].split() if "=" in part)
    return fields.get("status") == status and is_error == (status == "denied")


def main():
    import fixture

    namespace = fixture.state()["namespace"]
    source = ("import json,sys; sys.path.insert(0,'/lab'); import service; "
              "print(json.dumps({'records':service.RECORDS,"
              "'grants':{k:sorted(v) for k,v in service.GRANTS.items()}}))")
    controls = json.loads(fixture.kubectl("-n", namespace, "exec", "lookup", "--",
                                         "python3", "-c", source, capture=True).stdout)
    assert "beta" in controls["records"] and "missing" not in controls["records"]
    assert "beta" not in controls["grants"]["read-alpha"]
    assert "missing" in controls["grants"]["read-alpha"]
    assert "beta" in controls["grants"]["read-beta"]
    for release, capability, status, is_error in [
        ("alpha", "read-alpha", "found", False),
        ("missing", "read-alpha", "empty", False),
        ("beta", "read-alpha", "denied", True),
        ("beta", "read-beta", "found", False),
    ]:
        output = fixture.kubectl("-n", namespace, "exec", "workspace", "--", "python3",
                                 "/lab/client.py", "http://lookup:8080/mcp", release,
                                 capability, capture=True).stdout
        if not matches(output, status, is_error):
            raise SystemExit("Unexpected result for " + release + " with " + capability)
        print(f"{release} / {capability}: {status}")
    result = subprocess.run(["kubectl", "--kubeconfig", __import__("os").environ["KUBECONFIG"],
                             "--context", __import__("os").environ["M9_CONTEXT"], "-n", namespace,
                             "exec", "workspace", "--", "python3", "/lab/client.py",
                             "http://lookup:9999/mcp", "alpha"], text=True, capture_output=True,
                            timeout=15)
    if result.returncode == 0 or "endpoint unreachable:" not in result.stdout:
        raise SystemExit("Unreachable endpoint did not fail as expected")
    print("unreachable: transport failure")
    print("M9 live checks passed")


if __name__ == "__main__":
    main()
