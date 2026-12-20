# infra/chaos: hypotheses you can falsify

Each file in `experiments/` is a Chaos Mesh manifest that opens with a header: **hypothesis, steady state (tied to an SLO in
`examples/shop-api/after/service.yaml`), injection, blast radius, abort condition**. The same facts live in
`provingground.dev/*` annotations, which `scripts/gameday.sh` reads, so the script and the documentation cannot disagree.

| Experiment | Fault | SLO under test |
|---|---|---|
| `pod-kill.yaml` | `Schedule` -> `PodChaos` pod-kill, 1 of 3 pods every 30s | availability |
| `pod-failure.yaml` | `PodChaos` pod-failure, 1 pod for 2m | availability |
| `network-delay.yaml` | `NetworkChaos` +150ms shop-api -> orders-db | latency |
| `network-loss.yaml` | `NetworkChaos` 20% loss shop-api -> orders-db | availability |
| `cpu-stress.yaml` | `StressChaos` 2 workers at 80% on 1 pod | latency |
| `workflow-gameday.yaml` | `Workflow`: kill, recover, delay, recover, stress (serial) | both |

## Running one

```bash
scripts/demo-kind.sh                  # once
scripts/gameday.sh pod-kill           # baseline check -> inject -> watch -> remove -> result JSON in out/gameday/
```

The runner refuses to inject unless the SLI is healthy first, aborts and removes the fault if the 1m error ratio crosses the
abort threshold or Prometheus goes silent for three polls, and always removes the fault on exit. A hypothesis that turns out
false still exits 0 (it is a finding); an automatic abort exits 1.

`results/example-pod-kill.json` is a **synthetic** example result (`"synthetic": true`) showing the format and a refuted
hypothesis. Real runs write `"synthetic": false`. Feed either to `pgctl postmortem new` to start a blameless postmortem.

## Verification status

- All five experiment manifests and the Workflow were validated offline against the Chaos Mesh **v2.7.2** CRD schemas
  (unknown fields rejected). That proves the YAML shape, not that the faults behave as intended.
- `scripts/gameday.sh` control flow (steady-state gate, auto-abort, cleanup, result JSON) is covered by
  `scripts/tests/test_gameday_sh.py` against a **kubectl test double**.
- **Not exercised:** a real Chaos Mesh install, real faults, a real Prometheus, kind. The first live run is the real test.
- The latency and loss hypotheses are genuinely uncertain (TCP retransmits can exceed the 300ms dependency timeout). A refuted
  result is a legitimate outcome.
