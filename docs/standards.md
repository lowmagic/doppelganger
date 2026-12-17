# Standards

This repository follows the [org standards](org-standards.md) and the standards for its topics
([containers](org-standards-containers.md), [python](org-standards-python.md)), unchanged copies of
[lowmagic's](https://github.com/lowmagic/.github/tree/main/code-standards). `.org-standards` lists the topics it
copies beyond the general one. The project owns application code, tests, CI, and portable packaging. The infra
repository owns deployment values, placement, image pins, and encrypted secrets.

## Overrides

- The CLI uses Typer in place of argparse. Command functions delegate planning and API orchestration.
- HTTP boundary tests use respx with real httpx clients. Reconciliation tests use Protocol fakes.
  Tests follow the upstream ban on unittest.mock and unittest.TestCase.

Models and URL functions are independent of transport and presentation. Config parses TOML and credentials.
Clients translate provider responses into domain records. Reconciliation uses Protocols and owns convergence
policy. The CLI handles presentation and process lifecycle.
