# M8 managed fixture: running the checks

The fixture returns a
fixed diff; it does not generate or evaluate code. It uses `claude-default`, a
synthetic credential and a run-named in-cluster HTTP endpoint. It does not change
the installed default Harness or ModelConfig.

From the root of the flat learner checkout, run the offline checks:

```bash
env -i HOME="$HOME" PATH="$PATH" TERM=dumb LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest discover -s m8/managed -v
```

## Run the managed check on the dedicated kind cluster

The validator needs kagent 1.0.2, the installed `claude-default` Harness,
`kubectl ate`, Python 3 and the `python:3.12.10-alpine` image available to the
cluster. The image may need to be loaded into kind beforehand. The run also
needs a free local port 18088. No external model or credential is used.

Create an empty private evidence directory and use the exact kubeconfig and
context for the disposable kind cluster. Substitute the two placeholders:

```bash
mkdir -m 700 "$HOME/m8-managed-evidence"
env -i HOME="$HOME" PATH="$PATH" TERM=dumb LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 \
  python3 platform/m8/managed/run.py \
  /absolute/path/to/kubeconfig kind-CLUSTER "$HOME/m8-managed-evidence"
```

The script checks the context's API server against `kind get kubeconfig`, creates
uniquely named objects using `create` rather than `apply`, opens a kagent Session,
and invokes the Agent. `managed.patch` is written only if the completed task's
single text part exactly equals the pinned fixture diff. The file is intended for
the independent Git patch tests; it is not applied by this runner.

Inspect `target.json`, `agent.json`, `session.json`, `invoke.json`, `fixture.log`,
`pods.txt`, `actors.txt`, and `cleanup.txt` in the evidence directory. Pod and
Actor captures are point-in-time observations, not proof of the full runtime
lifecycle. The Actor inventory uses `kubectl-ate` directly. An inventory failure
creates `actors.txt.error` and makes the run fail even if the diff was returned.
On a rollout or Agent readiness error, the runner records the safe error category
and selected Agent and Deployment condition fields in `readiness-*.txt` before
cleanup. Capture `*.error` files too. A zero exit and the cleanup confirmation
are required; repeat the checks in your own environment.

If Session or object creation has an unknown outcome, or cleanup fails, the
script stops rather than guessing. Keep the evidence directory and use its
`target.json`, `owned.json`, and request ID to investigate on the same cluster.
Do not delete objects solely by name: compare their UID and run label with the
recorded ownership first. A Session with an unknown create outcome requires
manual investigation before deleting any of the supporting objects.
