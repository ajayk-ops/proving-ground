# SLI catalog (ratio of good / valid events)

| Journey type | SLI | Good event | Valid event | Notes |
|---|---|---|---|---|
| Request/response API | Availability | non-5xx (and not timed out) | all requests excluding health checks | count 429 as bad only if you promised capacity |
| Request/response API | Latency | response faster than threshold T | all valid requests | choose T from user tolerance; one threshold per tier (e.g. 300 ms) |
| Pipeline / batch | Freshness | output updated within T | scheduled runs | measure age of newest output, not job exit code |
| Storage / data | Durability / correctness | reads that return what was written | verified reads (canary/checksum) | needs a prober; metrics alone cannot show silent corruption |
| Async queue | Delivery latency | processed within T of enqueue | enqueued messages | watch for poison-message starvation |

Prometheus shape (the `{window}` token is substituted by the generator):

```
sum(rate(http_requests_total{service="shop-api",code=~"5.."}[{window}]))
  / sum(rate(http_requests_total{service="shop-api"}[{window}]))
```
Latency as an error ratio: `1 - (rate(request_duration_seconds_bucket{le="0.3"}[{window}]) / rate(request_duration_seconds_count[{window}]))`.
