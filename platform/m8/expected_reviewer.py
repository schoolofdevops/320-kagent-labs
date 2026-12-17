def decision(checks):
    """Return the release decision for a list of check results."""
    return "release" if checks and all(x == "pass" for x in checks) else "hold"
