# Pre-flight checklist (all must be yes)
- [ ] `kubectl config current-context` is `kind-*` and the command uses `--context kind-<name>` explicitly.
- [ ] Target Deployment has >= 2 ready replicas and a PodDisruptionBudget.
- [ ] Readiness/liveness probes exist; a rollout is not in progress.
- [ ] SLO recording/alert rules are loaded; the fast-burn alert is wired as an abort signal.
- [ ] Baseline steady state observed for >= one long evaluation window with no active alerts.
- [ ] Load generator running (or traffic synthetic) so the SLI has events to measure.
- [ ] Rollback command written and tested on a no-op.
- [ ] Time box and an owner are written down. Experiment is attended.
