# DR exercise plan (template)

Use this template to plan, run and record one disaster recovery exercise. Copy it to the service's own repository or wiki, fill in every field, and keep the completed copy as **evidence** for the service's tier ([DR tiering, section 7](tiering.md#7-evidence-a-tier-n-service-must-be-able-to-show)).

> Values in *italics* are an illustrative worked example for the fictional `shop-api` (tier 1: RPO 15 min, RTO 60 min). Delete them when you copy the template.

A good exercise is designed to **find** problems. A plan whose success is guaranteed in advance is a demonstration, which has its place but does not earn evidence credit.

---

## 1. Summary

| Field | Entry |
|---|---|
| Exercise ID | *DR-2026-Q1-shop-api-01* |
| Service, tier | *`shop-api`, tier 1* |
| Exercise type | Tabletop / non-production dry run / production drill (choose one; see section 3) |
| Scenario | *Primary-region storage impairment. Tabletop of the unplanned-failover decision (data-loss estimate from Last Sync Time, approvals), plus a hands-on planned failover and failback of a pre-production geo-redundant account* |
| Date, window (UTC) | *to be scheduled; 4-hour window in a low-traffic period* |
| Environment | *Pre-production mirror with production-shaped data volume* |
| Exercise owner (role) | *platform-team* |
| Service owner (role) | *team-checkout* |
| Declared targets | *RPO 15 min, RTO 60 min (from `service.yaml`)* |

## 2. Objectives

State what you want to *learn*, not just what you want to pass.

1. Measure the achieved **RTO** and **RPO**, with timestamps, against the declared targets.
2. Verify that the runbook can be executed by someone who did not write it, exactly as written.
3. Verify detection: did the right alert fire, to the right role, in time?
4. Verify data integrity after recovery.
5. Find single-region dependencies and capacity limits in the recovery location.
6. *(Optional)* Verify failback.

## 3. Exercise type and guardrails

| Type | Real systems touched | Use for |
|---|---|---|
| Tabletop | None. A facilitated walk-through of a scenario | Decisions, roles, communications, runbook gaps |
| Non-production dry run | A production-like environment, real failover mechanics | Measuring RTO and RPO, validating the runbook and automation |
| Production drill | Production | The only proof that production works; only after dry runs pass, with a defined blast radius |

**Guardrails (all must be true before injection):**

- [ ] Blast radius defined and approved: *only the pre-production storage account and the pre-production `shop-api` deployment.*
- [ ] **Abort conditions** written down, with an owner empowered to stop (see section 8).
- [ ] A **rollback or recovery path** exists for the exercise itself, and has been read by the person who would run it.
- [ ] No overlap with a release, a change freeze, or a business-critical period.
- [ ] If any production component is in scope: error budget remaining is above 50% ([budget policy](../slo/shop-api-slo-spec.md#5-error-budget-policy)), and customer support has been told.
- [ ] Stakeholders informed, including anyone who would be paged by the induced failure.

## 4. Roles

Roles, not names. One person may hold more than one role in a small team, except the observer.

| Role | Responsibility |
|---|---|
| Exercise lead | Runs the clock; calls start, stop and abort |
| Operator(s) | Executes the runbook as written; does not improvise without recording it |
| Observer / scribe | Records timestamps, deviations and surprises. Does **not** operate |
| Service owner | Judges application correctness after recovery; accepts data-loss findings |
| Incident commander (simulated) | Practises declaring, communicating, escalating |
| Safety officer | Holds the abort authority for the exercise |

## 5. Preconditions

- [ ] Environment mirrors production in the dimensions that matter to the scenario (data volume, SKU, redundancy configuration, network rules).
- [ ] Baseline captured: request rate, error ratio, latency, replication state (*Last Sync Time*), data checksums or record counts.
- [ ] Monitoring and alerting working and reachable from the operators' location.
- [ ] Recovery location prepared: quota and capacity confirmed, identities and secrets available, network paths open.
- [ ] Backups verified as present and restorable. *(If the scenario depends on them.)*
- [ ] Runbook version fixed and shared: [*regional outage and storage failover*](../runbooks/regional-outage-storage-failover.md).
- [ ] Tooling and permissions verified for the operators, not the exercise lead.

## 6. Scenario and injection

| Element | Entry |
|---|---|
| Failure injected | *Scripted "primary region impaired" inject for the tabletop. Hands-on: a planned failover of the pre-production account per the runbook (both regions healthy, so no data loss is expected). The vendor documents planned failover as the way to test* |
| Injection method | Describe exactly: command, console steps, or tooling. *Not "break the region"* |
| Start trigger | *Exercise lead says "start"; T0 recorded* |
| Scenario variations | Optional: *replication lag artificially present; secondary quota nearly exhausted* |
| Information given to operators | Realistic: symptoms and alerts only, not the cause. Reveal more only if the exercise would stall |

## 7. Run sheet

Fill the times during the exercise. T0 is the moment user-visible impact begins in the scenario.

| Step | Expected | Owner | Planned | Actual (UTC) | Notes and deviations |
|---|---|---|---|---|---|
| T0: failure injected | Impact begins | Exercise lead | | | |
| Alert fires | Page to the on-call within *5 min* | Observer | | | |
| Incident declared, roles assigned | Within *10 min* | Incident commander | | | |
| Scope confirmed from two sources | Service Health or equivalent plus own telemetry | Operator | | | |
| *Last Sync Time* captured | Value and read time recorded | Operator | | | |
| Data-loss estimate computed | Compared with RPO | Operator, service owner | | | |
| Decision recorded | Fail over / wait, with approver | Incident commander | | | |
| Failover executed | Per runbook | Operator | | | |
| Service restored (T-recovered) | Checks pass | Operator | | | |
| Data integrity verified | Reconciliation complete | Service owner | | | |
| Redundancy rebuilt | Geo-redundancy restored | Operator | | | |
| *(Optional)* Failback | Per runbook | Operator | | | |
| Exercise ended | | Exercise lead | | | |

## 8. Abort conditions

Stop the exercise and move to recovery of the exercise itself if **any** of these occurs:

- Any impact outside the declared blast radius.
- Data loss in a system that the exercise did not intend to put at risk.
- Operators cannot proceed safely and the runbook has no path forward.
- An unrelated production incident begins.
- The exercise lead or safety officer calls it.

Record what triggered the abort, what was restored, and how long it took. An abort is a finding.

## 9. Success criteria

Define the **pass, partial and fail** thresholds before the exercise. Numbers below are for a tier 1 service and should be replaced with the service's own declared targets.

| # | Criterion | Measure | Pass | Fail |
|---|---|---|---|---|
| S1 | Achieved RTO | T-recovered minus T0 | At or under 60 min | Over 60 min |
| S2 | Achieved RPO | Newest lost write vs last recovered write, measured by reconciliation. For the tabletop path, the estimate from the *Last Sync Time* gap | At or under 15 min | Over 15 min |
| S3 | Detection | Time from T0 to the first correct alert reaching a human | At or under 5 min | Over 10 min, or no alert |
| S4 | Runbook fidelity | Steps executed as written by an operator who did not author them | No step needed improvisation | A step was wrong, missing or unsafe |
| S5 | Data integrity | Record counts and checksums match expectations after recovery, apart from the measured loss | 100% match | Unexplained difference |
| S6 | Service health after recovery | Error ratio and latency within SLO for 30 min | Within SLO | Not within SLO |
| S7 | Communications | Initial update within 10 min, then on cadence | Met | Missed |
| S8 | Redundancy restored | Geo-redundancy re-established and verified, with a recorded time | Done within the window | Not done |
| S9 | No unplanned impact | Nothing outside the blast radius | None | Any |

**Overall result**

- **Pass:** all of S1 to S9 pass.
- **Partial:** S1 or S2 passes, and failures are limited to S3, S4, S7 or S8 with action items. The tier's evidence is valid only for the criteria that passed.
- **Fail:** S1, S2, S5 or S9 fail. The service's declared targets are **not** demonstrated; open a high-priority action item and schedule a re-test.

An RTO or RPO that is *met by luck* (for example, because replication happened to be current) is called out explicitly in the report and not counted as demonstrating design.

## 10. Evidence to capture

Keep these with the exercise record, because they are what turns the exercise into evidence ([DR tiering](tiering.md#7-evidence-a-tier-n-service-must-be-able-to-show), E9 and E10):

- The filled run sheet with UTC timestamps.
- Screenshots or exports of the alerts, the failover operation, and the dashboards before, during and after.
- *Last Sync Time* readings and the data-loss reconciliation output.
- Command history or automation logs.
- Integrity check results.
- The list of deviations from the runbook, and the edited runbook.
- The error ratio and latency series over the whole window.

## 11. After the exercise

1. **Debrief** within 48 hours, while memory is fresh. Facilitated, systems-focused, with the observer's notes as the record.
2. **Report** within one week: what was tested, result per criterion, measured RTO and RPO, deviations, findings.
3. **Action items** with type (prevent, detect, mitigate, process), owner role, due date and priority, tracked to completion. Use the postmortem format; [the sample](../postmortems/2026-01-15-pod-kill-checkout.md) shows one.
4. **Update artifacts:** the runbook, the tier or the targets if reality disagreed with them, the monitoring.
5. **Schedule the re-test** for any Fail or Partial result, inside the cadence for the tier.
6. **Attach the report** where the assessment can find it, so the service's DR evidence is current. Until it is, the corresponding questions remain open.

## 12. Sign-off

| Role | Decision | Date |
|---|---|---|
| Exercise lead | Exercise completed as planned / with deviations | |
| Service owner | Findings accepted; targets demonstrated / not demonstrated | |
| Platform owner | Platform-side findings accepted | |

## Appendix: scenario ideas by scope

| Scope | Scenario | Notes |
|---|---|---|
| Pod and node | Kill pods, drain a node, exhaust node resources | Runs on the local kind demo. See the pod-kill example. |
| Zone | Cordon and drain all nodes in one zone label | In a real cloud, zone-level fault injection needs the provider's tooling and approval |
| Dependency | Block the database or payments sandbox | Tests degradation and circuit-breaking, not only failover |
| Data | Restore the database from backup into an isolated environment; verify integrity | Tests the control that replication does not provide |
| Region | Planned failover of a non-production geo-redundant account; full failover of a non-production stack | Needs a real cloud environment |
| Process | Tabletop: loss of the incident commander, the on-call tool, or the chat system | Tests the humans-and-tools layer |
