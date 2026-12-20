# Error budget policy (template)

Service: <name>  Owner: <team>  Reviewed: <date>  Next review: <date>

| Budget remaining (rolling window) | Action |
|---|---|
| > 50% | Normal feature velocity. |
| 25-50% | Reliability work is scheduled in the next sprint; risky changes need a rollback plan reviewed by a second engineer. |
| 0-25% | Feature releases pause except security fixes and reliability fixes; weekly budget review. |
| exhausted | Freeze changes except those that restore budget; incident-style review; exit criteria written down. |

Exceptions require a named approver and an expiry date. Budget burned by an external dependency or a
planned, announced experiment is recorded separately but still counts toward the number.
