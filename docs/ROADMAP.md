# Roadmap

| Slice | User-visible result | Requirements | Check | Status |
| --- | --- | --- | --- | --- |
| 1 | Install and check the package | BUILD-1 | `uv sync --frozen` and `make check` | Done |
| 2 | Configure ownership and filtering | CONFIG-1 | Config and URL tests | Done |
| 3 | Inventory providers and recover ambiguous migrations | API-1, API-2 | HTTP boundary tests | Done |
| 4 | Reconcile mirrors and report health | RECONCILE-1, STATUS-1 | Reconciliation tests | Done |
| 5 | Run reconciliation with predictable output and locking | CLI-1 | CLI and lock tests | Done |
| 6 | Run under Compose or systemd and publish images | DEPLOY-1 | Review deployment artifacts and run `make check` | Done |
| 7 | Stage the NAS service in infra | DEPLOY-1 | Run infra's `make check` | Done |
