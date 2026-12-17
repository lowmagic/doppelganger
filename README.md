<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/doppelganger-lockup-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/doppelganger-lockup-light.svg" />
    <img src="docs/assets/doppelganger-lockup-light.svg" alt="doppelganger" width="300" />
  </picture>
</p>

`doppel` reconciles a GitHub account and explicitly configured organizations into one-way Forgejo pull mirrors.
Forgejo schedules Git fetches. Each reconciliation reads fresh inventories and creates missing mirrors or updates
their interval and visibility.

Install uv 0.13.8, then run `uv sync --frozen`. Copy [config.example.toml](config.example.toml) to
`config.toml`, edit the owners and Forgejo URL, and export the two tokens from your secret store.

```sh
uv run doppel validate --verbose
uv run doppel plan
uv run doppel apply
uv run doppel status --json
make check
```

Use `discover` to list eligible GitHub repositories, `sync` to enqueue an immediate Forgejo fetch, and `daemon`
to apply immediately and repeat. Use `--repo OWNER/NAME` on discover, plan, apply, status, and sync.
`--json` emits a JSON object per run. `--verbose` sends progress and retry notices to stderr.

## Tokens

Set `GITHUB_TOKEN` and `FORGEJO_TOKEN` in the environment. Use [the example env file](.env.example) as the
shape of a protected Compose env file.

- **GitHub fine-grained PAT.** Select every repository you want mirrored. Grant repository **Metadata: Read-only**
  for discovery and add **Contents: Read-only** for private mirror creation and sync. A fine-grained token
  covers one resource owner, either the personal account or one organization. Check organization approval requirements.
  [GitHub PAT setup](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)
- **GitHub classic PAT.** For private personal and multi-org coverage, use `repo`. For public-only mirroring,
  use `public_repo` and `read:org`. Check that each organization allows classic tokens and authorize
  the token for enforced SSO. Public repositories are cloned anonymously by Forgejo.
- **Forgejo PAT.** Use `write:repository`, `read:user`, and, for target organizations, `read:organization`.
  A single account token can cover its own namespace and organizations it owns or manages. Create target owners
  before validation. A separate personal namespace requires an administrator token for private inventory access.

### Rotate credentials

1. Issue a replacement token with equivalent access. Update the secret store and restart the daemon, or reload
   the environment before the next standalone run. Run `doppel validate`.
2. For GitHub rotation, update each existing private pull mirror's upstream authentication in Forgejo's
   repository mirror settings or through the supported administrative procedure for your Forgejo version.
   Forgejo persists the authentication during migration in its internal storage or bare repository configuration.
   Updating the environment supplies the new credential to future migrations.
3. Trigger a sync and verify that Forgejo advances the last successful mirror update for each private mirror.
   Revoke the former token after verification. If the installed version has no supported update path, back up the
   repository and rehearse a controlled migration into an alternate destination before changing the existing mirror.

## Configuration and exit codes

`--config` takes precedence over `DOPPEL_CONFIG`, which takes precedence over `./config.toml`. The
[example configuration](config.example.toml) documents all settings and defaults.

- Omitting `forgejo.owner` preserves `owner/repo`. Use `owner_map` to remap selected namespaces. With
  `forgejo.owner`, `org-prefix` prefixes organization repos, `owner-prefix` prefixes every repo, and
  `flat` keeps repo names. Prefixes use `naming_separator`. A conflicting destination is skipped.
- Eligibility applies repository selection, visibility, fork and archived flags, then include and exclude globs.
  Globs match lowercase `owner/name` and exclusions win. Excluded repos remain visible to inventory comparison.
- `private = true` makes every mirror private. A private upstream always gets a private mirror.
  Location drift is reported at the existing destination. Renamed or transferred repositories can get a new
  mirror while their former mirrors remain available.
- TLS verification is enabled. Mount a PEM CA bundle and set `forgejo.ca_bundle` for Forgejo-specific trust,
  or set `SSL_CERT_FILE` for the default client trust store. Both API and clone base URLs use HTTPS.
  Distinct connect/read timeouts and bounded retries are configured under `[reconcile]`.
- A zero last-update timestamp is migrating during the grace window and failed afterward. A completed
  mirror is stale if its last update exceeds the threshold or its interval is disabled. Run `status`
  after apply or sync to refresh health. A lock file coordinates processes using the same path.

| Code | Meaning |
| --- | --- |
| 0 | Successful run |
| 1 | One or more repository mutations failed |
| 2 | Invalid configuration or arguments, API/authentication/permission or TLS failure, exhausted rate limit, or incomplete inventory |
| 3 | Another run holds the lock |
| 4 | Findings require attention, including collisions, location drift, stale or failed mirrors, moves, and missing or unexpected upstreams |

## Deployment

**Compose or TrueNAS Custom App.** Copy `.env.example` to `.env` and restrict it to its owner. Create `data/`
owned by UID/GID 3107 and set `lock_path = "/data/doppel.lock"` to coordinate containers sharing the mount.
Run `docker compose up -d --build` for a local build. For a TrueNAS Custom App, use the Compose service with
absolute mount paths and a published image pinned by digest. Provide network access to the APIs and ensure
Forgejo itself can reach GitHub to fetch. There are no inbound ports.

**systemd.** Install `doppel` at `/usr/local/bin/doppel`, accessible to the dynamic user. Place the
configuration in `/etc/doppelganger/config.toml` and both environment variables in root-only
`/etc/doppelganger/env`. Set `lock_path = "/run/doppelganger/doppel.lock"` and give the service read access
to the config and any CA bundle. Install both [units](deploy/systemd), run `systemctl daemon-reload`, then
`systemctl enable --now doppelganger.timer`. View results with `journalctl -u doppelganger.service`.

## What Forgejo mirrors

Forgejo continuously fetches Git commits, branches, and tags. Upstream branch and tag deletions are
pruned on sync, and force pushes can replace ref histories. Use snapshots for recovery from these changes.

Set `lfs = true` to request LFS objects on the initial migration. Large migrations may need a higher
Forgejo `[migrations] MAX_TIMEOUT`. Ongoing fetches cover Git refs. Verify your Forgejo version's LFS
mirror settings and test a clone with LFS enabled to confirm object availability.

Issues, pull requests, review comments, labels, milestones, release descriptions, and release binaries
need a separate backup. GitHub wikis are separate `<repo>.wiki.git` repositories.

## Snapshot retention and recovery

Snapshot the Forgejo datasets on the NAS fast pool and replicate them nightly to the storage pool.
An example retention schedule is 48 hourly, 30 daily, 12 weekly, and 12 monthly snapshots. Include
Forgejo's database and LFS storage in consistent backups when you need full instance recovery.

1. **GitHub outage.** Clone the surviving mirror directly from Forgejo. For complete ref recovery, use
   `git clone --mirror https://git.example.com/example/project.git`.
2. **Writable failover.** Stop reconciliation for the affected destination and back up the mirror.
   Convert the pull mirror to a regular repository in its Forgejo settings. Point collaborators at
   Forgejo and coordinate with them before resuming upstream writes or any mirroring.
3. **A destructive change has already synced.** Identify a pre-event snapshot under `.zfs/snapshot/`
   or on the replica. Copy the repository's bare `.git` directory into a recovery location. Verify it
   with `git fsck --full` and inspect its refs. Push the recovered refs into a new Forgejo repository
   for review. For an in-place restore, stop Forgejo and its sync jobs first, back up current state,
   then restore the verified bare repository with the correct ownership and restore associated storage
   from the same backup if needed.

For permission errors run `validate --verbose` and check token scope, owner membership, and GitHub SSO.
For stale or failed mirrors inspect the Forgejo migration and mirror logs, check egress and credentials,
and use `sync` once the mirror has completed its initial migration.
