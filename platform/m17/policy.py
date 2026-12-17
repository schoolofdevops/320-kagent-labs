"""Pure decisions used by the M17 teaching fixture, not kagent policy."""

TEAMS = frozenset(("checkout", "payments"))


def gateway(caller, target):
    return "allow" if caller in TEAMS and caller == target else "deny"


def egress(actor, destination):
    return "allow" if actor in TEAMS and destination == actor + "-tool" else "deny"


def cleanup_allowed(namespace, saved_uid, actual_uid, owned):
    return bool(namespace.startswith("m17-") and saved_uid and
                saved_uid == actual_uid and owned)
