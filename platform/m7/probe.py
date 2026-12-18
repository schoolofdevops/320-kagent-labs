"""Extract an M7 readiness error from mixed worker log lines."""
import json
import sys
from datetime import datetime


def parse_time(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return parsed


def find(lines, template, boundary):
    start = parse_time(boundary)
    result = None
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or not isinstance(entry.get("req"), dict):
            continue
        name = entry["req"].get("actor_template_name", "")
        error = entry.get("err")
        try:
            timestamp = entry["time"]
            recent = parse_time(timestamp) >= start
        except (KeyError, TypeError, ValueError):
            continue
        if name == template and recent and isinstance(error, str) and "wakeup probe" in error:
            result = {"template": name, "time": timestamp, "boundary": boundary, "err": error}
    if result is None:
        raise ValueError("M7 readiness probe error not found")
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(find(sys.stdin, sys.argv[1], sys.argv[2])))
    except (ValueError, IndexError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
