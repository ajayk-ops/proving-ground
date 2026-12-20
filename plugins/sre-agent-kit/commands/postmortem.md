---
description: "Write and lint a blameless postmortem from a chaos experiment result or incident notes"
argument-hint: "<experiment-result.json | notes-file>"
allowed-tools: Read Grep Glob Write Edit Bash(pgctl *)
---
Run the `blameless-postmortem` skill on: $ARGUMENTS

Use the `postmortem-writer` subagent for the narrative. Facts come only from the input; unknowns are written
`UNKNOWN` with an action item. The result must pass `pgctl postmortem lint` and is a draft until a human
reviews it.
