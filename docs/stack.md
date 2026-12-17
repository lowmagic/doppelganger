# Stack decisions

## ADR-001. Native Forgejo pull mirrors

Forgejo owns Git transfer, scheduling, and credentials for existing private mirrors. The Python utility
keeps no inventory database. Each run compares complete provider inventories, and GitHub redirects
resolve formerly known names. Forgejo's native queue also handles manually requested syncs.

## ADR-002. Python CLI and OCI service

Python 3.13, uv, Typer, and synchronous httpx support a CLI and daemon with one reconciliation path.
A bounded thread pool runs independent writes. Linux advisory locking coordinates local invocations.
The daemon runs as an unprivileged OCI process on TrueNAS. A systemd timer can run the same apply command.
