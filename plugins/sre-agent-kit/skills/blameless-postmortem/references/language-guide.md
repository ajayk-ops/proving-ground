# Blameless language guide

| Avoid | Prefer | Why |
|---|---|---|
| "Human error", "operator error" | "The procedure allowed a destructive command without confirmation" | People act on the information and tools they have. |
| "X forgot to..." | "The checklist did not include..." | Memory is not a control. |
| "Should have known" | "The dashboard did not show..." | Hindsight bias. |
| "Root cause" | "Contributing factors" | Complex failures have several necessary conditions. |
| Names | Roles (`on-call engineer`) | Keep accountability at the system level. |
| "Carelessly", "negligent", "sloppy" | Describe the conditions | Judgement words end the inquiry. |

## Five whys, done properly
Stop at a condition you can change in the system (a missing guard, an unclear runbook, an untested
failover), not at a person. Branch when there are several answers.

## Action item anatomy
`AI-n | type | summary | owner role | due YYYY-MM-DD | priority P0-P3 | verification`
Good: "Add a PodDisruptionBudget (minAvailable 2) to shop-api; verified by re-running pod-kill and by rule K8S-REL-0xx."
Weak: "Be more careful with deploys."
