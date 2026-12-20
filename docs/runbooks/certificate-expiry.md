# Runbook: TLS certificate expiry

| Field | Value |
|---|---|
| Service | `shop-api` (fictional) at `shop.example.com`; the procedure applies to any TLS endpoint |
| Owner | `platform-team` (certificate automation and edge); `team-checkout` for application-held certificates |
| Related | [SLO burn](slo-burn.md), [SLO spec, section 2.3](../slo/shop-api-slo-spec.md#23-where-this-sli-is-blind) |
| Last reviewed | 2026-12-19 |

**Why this runbook exists.** An expired certificate is the most preventable cause of a total outage, and it is *invisible to server-side SLIs*: requests that fail the TLS handshake never reach the application, so `http_requests_total` shows no errors, only a drop in traffic. A service can be at 100% availability by its own metrics while no client can connect.

## 1. Trigger

| Signal | Source | Action level |
|---|---|---|
| Certificate expires in 30 days | Black-box probe or cert-manager metric | Ticket: confirm renewal is automated and healthy |
| In 14 days | Same | Ticket, owner assigned |
| In 7 days | Same | Escalate: automated renewal has not happened when it should have |
| In 3 days or fewer | Same | **Page** |
| Handshake failures, browser warnings, partner reports | External probe, support | **Incident now** (SEV1 if public edge) |

Queries, assuming the Prometheus blackbox exporter and cert-manager are deployed (if not, that gap is itself an action item):

```promql
# days until the earliest certificate in the served chain expires (blackbox exporter)
(probe_ssl_earliest_cert_expiry{instance="https://shop.example.com"} - time()) / 86400

# any probe failing right now
probe_success{instance="https://shop.example.com"} == 0

# cert-manager: days until each managed certificate expires
(certmanager_certificate_expiration_timestamp_seconds - time()) / 86400

# cert-manager: certificates that are not Ready
certmanager_certificate_ready_status{condition="False"} == 1
```

Example alert thresholds: warn when the first expression is below 14, page when below 3.

## 2. Impact

| Certificate | Effect when expired |
|---|---|
| Public edge (CDN, load balancer, ingress) | Every client that validates certificates fails. Browsers show a full-page warning, and with HSTS users cannot click through. API clients error out. **Server-side metrics look healthy.** |
| Internal ingress or service-to-service mTLS | Calls between services fail with handshake errors. These do show up as 5xx at the caller, so the [SLO burn](slo-burn.md) alerts can fire. |
| Intermediate or root certificate in the chain | Failures that depend on the client's trust store and cached intermediates. Partial, hard-to-reproduce outage. |
| Client certificate or signing certificate (webhooks, payment partner, token signing) | The *other party* rejects you, or your tokens stop validating. |

## 3. Triage

**What is the endpoint serving right now?** Run from outside the cluster, because the in-cluster view may differ.

```bash
HOST=shop.example.com
echo | openssl s_client -connect "$HOST:443" -servername "$HOST" 2>/dev/null \
  | openssl x509 -noout -subject -issuer -dates -ext subjectAltName

# Exit status 1 means "will expire within 14 days" (value is in seconds)
echo | openssl s_client -connect "$HOST:443" -servername "$HOST" 2>/dev/null \
  | openssl x509 -noout -checkend $((14*86400))

# Is the chain complete and does it verify? Look for "Verify return code: 0 (ok)"
echo | openssl s_client -connect "$HOST:443" -servername "$HOST" -showcerts 2>/dev/null \
  | grep -E 'Verify return code|^ *[0-9] s:|^ *i:'
```

**Who owns the certificate, and is it automated?**

```bash
kubectl get certificate -A
kubectl describe certificate <name> -n <ns>
kubectl get certificaterequest,order,challenge -n <ns>     # ACME flow, if used
kubectl get secret <tls-secret> -n <ns> -o jsonpath='{.data.tls\.crt}' \
  | base64 -d | openssl x509 -noout -subject -dates          # what is *stored* vs what is *served*
```

If the stored certificate is fresh but the served one is old, the renewal worked and something is still presenting the old certificate (a pod that loaded it at start-up, a stale load balancer binding, a cache).

## 4. Decision tree

```mermaid
flowchart TD
    A["Expiry alert or handshake failures"] --> B{"Already expired?"}
    B -->|"Yes"| INC["Declare incident.<br/>Go straight to mitigation"]
    B -->|"No, days left"| C{"Managed by automation?<br/>cert-manager, ACME, vault rotation"}
    C -->|"No, manual"| MAN["Run the manual renewal procedure.<br/>File an action to automate"]
    C -->|"Yes"| D{"Certificate Ready?"}
    D -->|"Ready, renewal scheduled"| OK["Alert threshold too eager,<br/>or renewal window is later.<br/>Verify the renewal time"]
    D -->|"Not Ready or stuck"| E{"Where is it stuck?"}
    E -->|"Issuer not ready"| ISS["Fix issuer: credentials,<br/>quota, CA reachability"]
    E -->|"Challenge pending"| CH["DNS or HTTP challenge failing:<br/>DNS record, ingress path, firewall"]
    E -->|"Rate limited by CA"| RL["Wait for limit reset or use<br/>a different issuer. Do not retry in a loop"]
    E -->|"Stored cert fresh, served stale"| RS["Reload the consumer:<br/>ingress reload, rolling restart"]
    INC --> M["Mitigation, section 5"]
    MAN --> M
    ISS --> M
    CH --> M
    RL --> M
    RS --> M
```

## 5. Mitigation

1. **Get a valid certificate by the fastest sanctioned path.** If automation is broken, issue manually from the same CA, or from a pre-agreed fallback issuer. For cert-manager, once the cause is fixed:

   ```bash
   cmctl renew <name> -n <ns>             # if the cmctl CLI is installed
   cmctl status certificate <name> -n <ns>
   ```

2. **Install it where it is consumed**, then make the consumer pick it up. Ingress controllers typically reload when the Secret changes; applications that read the certificate only at start-up need a rolling restart through the normal Deployment path, not an all-at-once restart.
3. **Serve the full chain.** The leaf plus its intermediates, in order. A leaf-only chain works for clients that already cache the intermediate and fails for the rest: this is the classic "works for me" partial outage.
4. **Never mitigate by disabling verification** on clients, or by asking customers to bypass warnings. It converts an availability problem into a security problem and will not work under HSTS.
5. **For an internal mTLS certificate**, rotate the leaf and, if the *issuing CA* is near expiry, plan the CA rollover as a separate, staged change: trust the new CA everywhere first, then issue from it, then retire the old one.

## 6. Verification

- [ ] The served certificate from an **external** vantage point shows the new dates and a complete chain (`Verify return code: 0 (ok)`).
- [ ] `probe_success` is 1 and the days-to-expiry expression has jumped to the new lifetime.
- [ ] cert-manager shows the certificate `Ready=True` and a future renewal time.
- [ ] Request rate has returned to its normal shape (compare with `offset 1w`), because a traffic *collapse* is the signature of this failure.
- [ ] An older client or a different TLS library connects (catches a chain problem a modern browser hides).
- [ ] Every other certificate issued by the same failed path is checked, not just the one that alerted.

## 7. Escalation

| When | Escalate to |
|---|---|
| Expired on a public endpoint | Incident commander and `platform-team` immediately |
| Issuer or CA problem | Security or PKI owner role; the CA's support channel |
| A partner is rejecting our certificate | Partner-integration owner; agree a rollover window |
| Any suspicion of key compromise | Security on-call. Revoke and re-key; do not just renew |

## 8. Post-incident and prevention

An expiry incident is a **process** failure, never a person's: the system allowed a known date to arrive without an owner. Typical action items:

- **Inventory.** Every certificate, including internal ones and CAs, with owner, issuer, expiry and the renewal mechanism. An unlisted certificate is an outage scheduled by nobody.
- **Detect.** Alert at several horizons (30, 14, 7, 3 days) from *two independent sources*: the issuer's view (cert-manager) and the black-box view of what is really served.
- **Prevent.** Automate renewal, and exercise it: issue short-lived certificates in a pre-production environment so the renewal path runs constantly and breaks there first. Public certificate lifetimes are also being shortened in steps by industry rule (CA/Browser Forum ballot SC-081v3, April 2025, set 200 days from March 2026 with further reductions to follow; check the Forum's current schedule), which makes manual renewal progressively unsustainable.
- **Measure.** Add the black-box probe as its own indicator in the [SLO spec](../slo/shop-api-slo-spec.md#23-where-this-sli-is-blind); today the server-side SLI cannot see this failure.
- **Write the postmortem** without naming individuals: [format and example](../postmortems/2026-01-15-pod-kill-checkout.md).
