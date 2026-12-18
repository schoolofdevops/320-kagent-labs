"""Deterministic release review; input and output are JSON."""
import json
import sys


def review(case):
    if not isinstance(case, dict) or not isinstance(case.get("release"), str) or not case["release"].strip():
        raise ValueError("release must be a nonempty string")
    if any(type(case.get(key)) is not bool for key in ("tests_passed", "security_passed")):
        raise ValueError("tests_passed and security_passed must be booleans")
    reasons = []
    if not case["tests_passed"]:
        reasons.append("tests failed")
    if not case["security_passed"]:
        reasons.append("security checks failed")
    return {"release": case["release"], "decision": "hold" if reasons else "approve", "reasons": reasons}


if __name__ == "__main__":
    try:
        print(json.dumps(review(json.load(sys.stdin)), sort_keys=True))
    except (ValueError, TypeError) as exc:
        print(f"invalid release evidence: {exc}", file=sys.stderr)
        sys.exit(2)
