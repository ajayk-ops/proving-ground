#!/usr/bin/env python3
"""Test double for kubectl, used by test_gameday_sh.py. Not a real cluster.

It answers only the calls scripts/gameday.sh makes. "Is a fault applied?" lives in a JSON state
file, and Prometheus instant queries get canned answers chosen by FAKE_SCENARIO (JSON):

  base        error ratio when no fault is applied
  during      1m error ratio while a fault is applied
  window      error ratio over the whole experiment window (any range other than 60s or baseline_s)
  baseline_s  the range used by the pre-injection steady-state query
  empty       true -> every query returns an empty result (no data)

FAKE_CONTEXT is the kubectl "current context" (default kind-proving-ground). A --context NAME
pair is stripped before logging and recorded in FAKE_LOG + ".ctx", so tests can check pinning.
Every invocation is appended to the file named by FAKE_LOG.
"""

import json
import os
import re
import sys
from urllib.parse import parse_qs, urlsplit

CHAOS_KINDS = {"schedule", "podchaos", "networkchaos", "stresschaos"}


def prometheus_response(query: str, applied: bool, scenario: dict) -> dict:
    window = int(re.search(r"\[(\d+)s\]", query).group(1))
    if scenario.get("empty"):
        result: list = []
    else:
        if window == scenario["baseline_s"] or (window == 60 and not applied):
            value = scenario["base"]
        elif window == 60:
            value = scenario["during"]
        else:
            value = scenario["window"]
        result = [{"metric": {}, "value": [1700000000, str(value)]}]
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


def main(argv: list[str]) -> int:
    if "--context" in argv:
        i = argv.index("--context")
        with open(os.environ["FAKE_LOG"] + ".ctx", "a", encoding="utf-8") as ctx_log:
            ctx_log.write(argv[i + 1] + "\n")
        del argv[i : i + 2]
    with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
        log.write(json.dumps(argv) + "\n")
    if argv[:2] == ["config", "current-context"]:
        print(os.environ.get("FAKE_CONTEXT", "kind-proving-ground"))
        return 0
    if not sys.stdin.isatty():
        sys.stdin.read()  # drain piped manifests so the sender never blocks
    state_path = os.environ["FAKE_STATE"]
    try:
        with open(state_path, encoding="utf-8") as fh:
            state = json.load(fh)
    except FileNotFoundError:
        state = {"applied": False}

    if argv[:2] == ["get", "--raw"]:
        query = parse_qs(urlsplit(argv[2]).query)["query"][0]
        print(
            json.dumps(
                prometheus_response(
                    query, state["applied"], json.loads(os.environ["FAKE_SCENARIO"])
                )
            )
        )
        return 0
    if "apply" in argv and any("/experiments/" in a for a in argv):
        state["applied"] = True
    elif "delete" in argv and any(a.split("/")[0] in CHAOS_KINDS for a in argv):
        state["applied"] = False
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    return 0  # cluster-info, get crd/deployment/configmap, delete job: all "exist"


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
