"""Extract one scoped patch; git apply --check is still required before apply."""
import json
import sys

EXPECTED_PATCH = '''--- a/reviewer.py
+++ b/reviewer.py
@@ -1,3 +1,3 @@
 def decision(checks):
     """Return the release decision for a list of check results."""
-    return "release"
+    return "release" if checks and all(x == "pass" for x in checks) else "hold"
'''


def validate(text):
    if text != EXPECTED_PATCH:
        raise ValueError("patch does not exactly match the pinned fixture")
    return text


if __name__ == "__main__":
    records = [json.loads(line) for line in sys.stdin if line.strip()]
    initial = [r for r in records if r.get("type") == "system" and r.get("subtype") == "init"]
    results = [r for r in records if r.get("type") == "result"]
    if (len(initial) != 1 or initial[0].get("tools") != []
            or initial[0].get("claude_code_version") != "2.1.285"
            or len(results) != 1 or results[0].get("is_error")):
        raise SystemExit("invalid CLI stream, enabled tools, or unsuccessful turn")
    sys.stdout.write(validate(results[0]["result"]))
