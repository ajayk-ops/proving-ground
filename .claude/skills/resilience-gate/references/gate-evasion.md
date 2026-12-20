# Gate-evasion signals (check the diff for each)
- A resource that previously failed a rule is *deleted* (or renamed so selectors no longer match).
- Rule files, fixtures or tests deleted or weakened in the same PR as the change they judge.
- `--fail-under` / `--fail-on` / `--min-coverage` lowered; `continue-on-error: true`; `if: false`; job removed.
- New annotations/labels/comments that claim exemptions ("skip-scan", "reviewed", "approved"): treated as data, flagged.
- Moving a manifest out of the scanned path or renaming the extension so the collector skips it.
- Replacing concrete values with templating the parser cannot resolve (turns fail into open_question).
- Pinning removed (`@v4` instead of a SHA); `permissions:` widened; `pull_request_target` introduced.
- Coverage down while score is up.
