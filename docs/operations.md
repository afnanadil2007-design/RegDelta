# Running and looking after a workspace

All commands go through `scripts/demo`:

```text
./scripts/demo <action> [sample|private|synthetic] [name]
```

`sample` is seeded with the fictional corpus, `private` keeps your documents on
the machine, and `synthetic` lets you approve fictional or public documents for
hosted analysis. The name keeps workspaces apart: each has its own PostgreSQL
container, volume, uploads and logs.

| Action | What it does |
| --- | --- |
| `preflight` | Checks ports, disk, memory and Node |
| `setup` | Installs the locked Python and Node dependencies |
| `prepare-models` | Downloads the two pinned models (about 1.25 GB) |
| `start` / `stop` | Starts or stops a workspace. Stop keeps all data and revokes any MCP token. |
| `status` | Checks the API, the database and the schema version |
| `logs` | Shows recent API and web logs |
| `mcp` | Serves the workspace to a local MCP client over STDIO |
| `mcp-token` / `mcp-revoke` | Issues or cancels the one-hour token for MCP over HTTP |
| `mcp-http` | Serves MCP over HTTP on `127.0.0.1:8064`; see [mcp.md](mcp.md) |

## Ports

| Workspace | Web | API | PostgreSQL |
| --- | --- | --- | --- |
| `sample` | 5173 | 8040 | 55436 |
| `synthetic` | 5194 | 8062 | 55442 |

To run a second workspace of the same kind, give it its own ports, and export
the same values for every later command on that workspace:

```bash
export RD_DEMO_DB_PORT=55450 RD_DEMO_API_PORT=8070 RD_DEMO_WEB_PORT=5200
./scripts/demo start synthetic second
```

## Updating

After pulling new code, stop and start the workspace. Starting applies any new
database migrations. Back up data you care about first:

```bash
docker exec regdelta-demo-synthetic-<name>-postgres-1 \
  sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > regdelta-backup.dump
```

A development database created before supersession dates recorded their basis
(migration 0008) does not apply its older supersession links until the graph is
rebuilt once with `make graph`.

Keep `.local/demo/<workspace>/` with that backup. It holds the database
password and the uploaded files, so treat it as private.

## When something fails

- **A port is busy.** The launcher names the listener. Choose other ports.
- **The page says the server is unreachable.** Run `status`, then `logs`.
- **AI Auto says a limit is in use.** The free plan limits tokens per minute and
  per day. Wait, or use rule-based comparison, which runs locally.
- **AI Auto is missing after a restart.** The key is read from your
  configuration directory. Start the workspace from a normal shell, one where
  `XDG_CONFIG_HOME` hasn't been redirected.
- **A volume exists without matching state.** The launcher refuses to touch it.
  Restore the workspace directory, or choose a new name.

## Retrieval evaluation

`make eval` uses its own database and volume. A full reranked run takes hours on
a laptop CPU. See [evaluation.md](evaluation.md).
