# infra/kind: local cluster with simulated availability zones

`kind-config.yaml` creates one control plane and three workers labelled `topology.kubernetes.io/zone: zone-a|b|c`.
The `after` Deployment spreads its three replicas across those zones, so `kubectl get pods -o wide` shows one per zone
and the chaos experiments in `../chaos` can kill or degrade one at a time.

**What this is not:** every "zone" is a container on one Docker host. It exercises scheduling, probes, PDBs
and failover logic. It says nothing about real cross-zone latency or independent failure domains.

## Use

```bash
scripts/demo-kind.sh     # create cluster, build + load image, install monitoring + Chaos Mesh, deploy `after`
scripts/gameday.sh pod-kill
scripts/teardown.sh      # delete the cluster
```

Prerequisites: Docker (running daemon), `kind` v0.33.0, `kubectl`, `helm` v3. The node image is pinned by digest in
`kind-config.yaml` (the default image of kind v0.33.0, taken from that release's source); if you use a different kind
version, bump both together.

`orders-db-stub.yaml` is a tiny HTTP stand-in for the orders database, deployed only in this demo so that
`NetworkChaos` has a real network path to degrade.

NetworkPolicy objects are applied, but whether they are *enforced* depends on the CNI in the kind node image
(recent kindnet releases do; verify with a deliberately blocked connection before relying on it).

## Status of this config

The files here were written against the kind v1alpha4 config schema and a Kubernetes 1.37 node image. They have **not**
been executed in the environment that authored them (no Docker daemon, no kind). Treat the first `demo-kind.sh` run as
the real test and expect to adjust.
