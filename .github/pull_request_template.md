## What and why

<!-- One or two sentences. Link the issue if there is one. -->

## How it was verified

<!-- Commands you ran and what they printed. "make lint test" at minimum. -->

## Checklist

- [ ] `make lint test` passes locally
- [ ] New or changed behaviour has a test (rules: a passing, a failing and a missing-evidence case)
- [ ] Data is synthetic: no real company, person, account, hostname or credential
- [ ] Docs updated where behaviour changed
- [ ] Commit messages follow Conventional Commits

### If this touches `.github/`, `action.yml`, hooks or the rule pack

- [ ] New third-party actions are pinned to a full commit SHA with a `# vX.Y.Z` comment
- [ ] Workflow `permissions` are no broader than before (explain any increase)
- [ ] No `pull_request_target`, no stored secrets, no `${{ github.event.* }}` inside `run:`
- [ ] `python .github/scripts/check_workflows.py` passes
