# Specification

A GitHub account owner needs an available copy of their Git repositories if GitHub goes down or access is lost.
Manually provisioning Forgejo pull mirrors leaves new repositories unprotected and hides configuration drift.

- **BUILD-1**. Ship an offline-checkable Python package with pinned tooling and a `mirrorctl` command.
- **CONFIG-1**. Accept TOML rules for ownership, eligibility, mirror settings, and runtime limits. Read tokens from the environment.
- **API-1**. Verify identity, enumerate private and public repositories across configured owners, and abort on an incomplete inventory.
- **API-2**. Use native pull mirrors. Recheck ambiguous creation responses before retrying. Keep credentials out of clone URLs and output.
- **RECONCILE-1**. Create missing mirrors and repair settings. Preserve private upstream visibility. Keep existing repositories intact during collisions, renames, transfers, and disappearance.
- **STATUS-1**. Distinguish migrating, failed, stale, and healthy mirrors, with named findings for anomalies.
- **CLI-1**. Provide discovery, planning, application, status, immediate sync, validation, and a signal-aware daemon. Use a process lock and stable JSON.
- **DEPLOY-1**. Ship OCI, Compose, and systemd packaging. The infra repo owns deployment names, placements, image pins, and encrypted tokens.

## Unknowns

The deployed Forgejo version and organization access will be confirmed by `mirrorctl validate` at first deploy.
Registry publication and the NAS rollout are tracked in infra.
