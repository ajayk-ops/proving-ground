# infra/observability: local Prometheus + Grafana for the SLOs

- `kube-prometheus-stack-values.yaml`: small values for the kind demo (Alertmanager, node-exporter and control-plane scraping
  off; 2-day retention; picks up ServiceMonitors and PrometheusRules from any namespace). Installed by `scripts/demo-kind.sh`
  with the chart version pinned there.
- `dashboards/shop-api-slo.json`: Grafana dashboard "shop-api SLO overview": availability SLI, error budget remaining, burn
  rates (1h/5m/6h/30m with the 14.4x and 6x page lines), request rate by code, p50/p95/p99, latency SLI, dependency outcomes,
  retries and circuit-breaker state.
- `kustomization.yaml`: `kubectl apply -k infra/observability` turns the JSON into a labelled ConfigMap that the Grafana sidecar
  loads, so the JSON file stays the single source of truth.

Access (ClusterIP only): `kubectl -n monitoring port-forward svc/kps-grafana 3000:80`. Grafana runs with the chart's default
admin credentials: fine for a throwaway local cluster, do not expose it.

The "error budget remaining" and "availability SLI" tiles use the dashboard's selected time range as the window, not a fixed
30 days; select 30d (once there is that much data) to match the SLO.

Status: JSON parses; the PromQL was written by hand and has not been run against a live Prometheus, nor loaded into Grafana.
Helm values keys were checked against the pinned chart's `values.yaml`; the chart itself was not installed.
