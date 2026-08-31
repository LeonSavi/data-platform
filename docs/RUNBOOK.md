# Runbook

> **Not everything here is built yet.** Sections marked **(not built)** describe the
> intended shape and will not run today. [`ROADMAP.md`](ROADMAP.md) is the authority on
> what exists. This file is kept because the shape is decided, not because it works.

## Mounting the V: drive read-only under WSL

This is layer 1 of the read-only guarantee. Do it before anything else.

Persistent, via `/etc/wsl.conf` — mounts every Windows drive read-only:

```ini
[automount]
enabled = true
options = "metadata,ro"
```

Then `wsl --shutdown` from Windows and reopen.

If you need the C: drive writable and only V: locked, skip `automount` and
mount V: by hand instead:

```bash
sudo mkdir -p /mnt/v
sudo mount -t drvfs 'V:' /mnt/v -o ro,uid=1000,gid=1000
```

Add to `/etc/fstab` to survive a restart:

```
V: /mnt/v drvfs ro,uid=1000,gid=1000,metadata 0 0
```

**Verify it took.** This must fail:

```bash
touch /mnt/v/canary   # expected: Read-only file system
```

Then point the platform at it and turn on the in-process check:

```bash
DP_SOURCE_ROOT=/mnt/v/your/folder
DP_REQUIRE_RO_MOUNT=true
```

With `DP_REQUIRE_RO_MOUNT=true`, the hub refuses to start if the OS would let
it write to the share. Leave it `false` on a dev laptop, where the synthetic
sample tree is deliberately writable.

## First run on a new machine

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh   # if uv is missing
git clone <repo> && cd data-platform
cp .env.example .env         # edit DP_SOURCE_ROOT
just install                 # or install-all for dagster + dbt
just seed                    # personal laptop only
just doctor
just test
```

`just doctor` prints the resolved configuration, counts readable files on the
share, and tells you whether the process can write to it.

## Running the hub

```bash
just hub                     # http://127.0.0.1:8080
```

Browser authentication is delegated to a reverse proxy doing SSO — bind to loopback and put
one in front. Scripts authenticate with **API tokens**, which the app does handle itself
(see [`adr/0006-api-tokens-read-only-default.md`](adr/0006-api-tokens-read-only-default.md)).
The `infra/` directory is empty; the Caddy config below is the intended shape, not a file
that exists.

## Running the pipeline

```bash
just install-all
just dagster                 # http://127.0.0.1:3000
```

The sensor polls `DP_SOURCE_ROOT` every `DP_SENSOR_INTERVAL` seconds. It only
ingests a file once its size and mtime have been stable across two consecutive
polls, which is what stops it reading a file that is still being copied onto
the share.

## When something breaks — **(not built)**

```bash
uv run dp incident <run_id>              # human-readable
uv run dp incident <run_id> --format=md  # paste into a coding agent
```

Check `docs/incidents/PLAYBOOK.md` first — if the failure is one you have seen
before, the fix is already written down.

## Connecting Hermes — **(not built)**

Hermes is the agent that fixes backend errors. At work it runs against the
Copilot licence:

```bash
export GITHUB_TOKEN=<your copilot token>
hermes --provider copilot -z "read docs/incidents/<run_id>/incident.md and propose a fix"
```

To give it typed access to this platform instead of pasted text, register the
hub as an MCP server once:

```bash
hermes mcp add data-platform -- uv run dp-hub mcp
hermes mcp list
```

Note that `hermes proxy` fronts Nous Portal and xAI only — it does **not**
proxy Copilot, so `DP_LLM_BASE` cannot be pointed at it to get Copilot
inference. Run Hermes as the agent for that.

## Deploying to the VPS — **(not built)**

```bash
cd infra && docker compose up -d
```

Or systemd directly — see `infra/data-platform.service`, which sets
`ReadOnlyPaths` on the source and `ProtectSystem=strict`. That makes layer 2
structural: the process cannot write to the share even if the application code
tries.
