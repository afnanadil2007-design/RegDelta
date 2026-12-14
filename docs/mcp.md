# Using RegDelta from an AI client

RegDelta has an [MCP](https://modelcontextprotocol.io) server, so an AI client can
read your indexed documents, compare them and, on your own computer, save a
draft for you to review. The server works against a running `synthetic`
workspace and only ever returns documents you approved for external use.

The passages a tool returns go to whatever model your client uses. That is the
point of the feature, and also the thing to think about before connecting it.

## Three ways to connect

| Transport | Reaches | Can it save anything? | Protected by |
| --- | --- | --- | --- |
| STDIO | A client on this computer | Yes, one confirmed action at a time | It is a local process |
| HTTP on `127.0.0.1` | A client on this computer | Yes, if the token's scope allows | A one-hour bearer token, plus confirmation |
| HTTP through a tunnel | A web client such as Claude | No, read tools only | Token, fixed hostname, isolated workspace |

## Tools

| Tool | Main arguments | What you get | What it saves | HTTP scope |
| --- | --- | --- | --- | --- |
| `list_documents` | `kind`, `limit` (≤50), `offset` | Approved PDF versions and their IDs | Nothing | read |
| `search_circulars` | `query`, `as_of`, `top_k`, `deeper` | Passages with character offsets | Nothing | read |
| `as_of_lookup` | `question`, `as_of`, `deeper` | Passages from circulars in force that day | Nothing | read |
| `get_obligations` | `circular_id` or `circular_number`, `as_of` | Requirements with offsets | Nothing | read |
| `prepare_assessment` | `circular_id`, `policy_pack_ids`, `as_of` | Requirements, drafting rules and a signed one-hour bundle | Nothing¹ | read |
| `search_policy_evidence` | `bundle`, `query`, `limit` (≤8) | Clauses from the manuals in the bundle | Nothing | read |
| `preview_policy_evidence` | `circular`, `obligations` (≤20), `policy_pack_ids`, `as_of`, `limit` (≤6) | Candidate clauses for text the client supplies | Nothing | read |
| `get_assessment_status` | `run_id` | Run status | Nothing | read |
| `get_assessment` | `run_id` | Findings, without analyst notes | Nothing | read |
| `submit_assessment` | `bundle`, `proposal` | A checked, saved run | An assessment with every decision pending | draft |
| `export_report` | `run_id`, `include_source_content` | A report revision | A PDF report | draft |
| `start_assessment` | `circular_id`, `policy_pack_ids`, `as_of` | A run ID | Starts RegDelta's hosted AI run | manage |
| `import_document` | `filename`, `sha256`, `kind` | A draft upload | A staged PDF from `mcp-imports` | manage |
| `publish_document` | `document_id`, `review` | An indexed document | Indexes the document | manage |

¹ The first use creates a signing key file in the workspace folder.

The last five ask you to confirm each call through MCP elicitation. A client
that can't show the question gets a refusal and nothing changes. After you
answer, the server checks permission and the source documents again, so a file
or version that changed while the question was open is refused.

Policy manuals are always chosen by ID. No tool defaults to "every manual".
`get_obligations` without `as_of` returns the latest approved version of a
circular whether or not it is in force, so pass a date when that matters.

## Common refusals

| Message | Meaning |
| --- | --- |
| `No approved circular version with this reference or ID in scope.` | Unknown, not approved, or not in force on that date |
| `Give either circular_number or circular_id.` | Send exactly one of them |
| `Client confirmation is unavailable. No change was made.` | The client can't ask you |
| `No change was approved.` | You declined |
| `This session does not permit that operation.` | The token's scope is too low |
| HTTP 401 | Token missing, wrong, expired or revoked |
| HTTP 403 | Unexpected `Host` or browser `Origin` |
| HTTP 413 | Request larger than 256 KB |

## STDIO

Start the workspace, then register the server. With Claude Code:

```bash
./scripts/demo start synthetic demo
claude mcp add --transport stdio regdelta -- /absolute/path/to/RegDelta/scripts/demo mcp synthetic demo
```

Other clients take the same command:

```json
{
  "mcpServers": {
    "regdelta": {
      "command": "/absolute/path/to/RegDelta/scripts/demo",
      "args": ["mcp", "synthetic", "demo"]
    }
  }
}
```

If the workspace uses non-default ports, give the client the same
`RD_DEMO_*_PORT` variables.

## HTTP on this computer

```bash
RD_MCP_SCOPE=read ./scripts/demo mcp-token synthetic demo   # read, draft or manage
./scripts/demo mcp-http synthetic demo                      # http://127.0.0.1:8064/mcp
./scripts/demo mcp-revoke synthetic demo
```

The token is written to `.local/demo/synthetic-demo/mcp-http.client-token`,
readable only by you. It lasts one hour. Issuing a new one replaces the old one,
and stopping the workspace revokes it.

## A temporary connection from Claude on the web

Claude's custom connectors connect from Anthropic's servers, so they need a
public HTTPS address. The steps below open one for as long as you keep the
terminals running. Do this only with fictional documents: the tunnel provider
terminates TLS and can see the traffic.

The server enforces these rules for a public hostname:

- the workspace name must start with `remote`, so your normal workspace can't
  be exposed by mistake;
- the write tools are removed, and write permission is refused even for a
  higher-scope token;
- only indexed documents are listed, not drafts or archived versions;
- only the configured hostname is accepted, and only Claude's browser origins.

Use a separate workspace with its own ports, and load only the demo PDFs.

```bash
export RD_DEMO_DB_PORT=55445 RD_DEMO_API_PORT=8066 RD_DEMO_WEB_PORT=5197
./scripts/demo start synthetic remote    # then upload at http://127.0.0.1:5197
```

In a second terminal, open the tunnel. It prints an address such as
`https://words-words.trycloudflare.com`:

```bash
cloudflared tunnel --url http://127.0.0.1:8064
```

In a third terminal (with the same three port variables), issue a read token and
serve. Give the hostname without `https://`:

```bash
./scripts/demo mcp-token synthetic remote
RD_MCP_PUBLIC_HOST=words-words.trycloudflare.com ./scripts/demo mcp-http synthetic remote
```

In Claude, open **Customize**, **Connectors**, **Add custom connector**. Enter
`https://words-words.trycloudflare.com/mcp`, choose **API key** as the sign-in
method, send it as a bearer token, and paste the contents of
`.local/demo/synthetic-remote/mcp-http.client-token`. Don't paste the token
into a chat, a screenshot or a file in the repository.

When you finish, stop the tunnel and the server with Ctrl+C, then:

```bash
./scripts/demo mcp-revoke synthetic remote
./scripts/demo stop synthetic remote
```

Remove the connector in Claude as well.

## Comparing a PDF attached to a chat

A custom connector can't receive a file, so there are two paths:

1. **Indexed circular.** Upload and confirm it in the web app first. Ask the
   client to use `prepare_assessment` and `search_policy_evidence`. Quotes and
   offsets come from RegDelta's own copy of the document.
2. **Attached circular.** The client reads the PDF itself and passes what it
   read to `preview_policy_evidence`. The result is labelled
   `CLIENT-EXTRACTED / PREVIEW / NOT INDEPENDENTLY VERIFIED`. RegDelta has not
   seen the file, so it can't confirm the quotes, the page numbers or that no
   requirement was missed. Nothing is saved.

A prompt for the second path:

> Read the attached circular. Then use the RegDelta tools to compare each
> requirement with the manual I name, as of 14 December 2026. Give the reference,
> issue date and effective date exactly as the file states them, and ask me if
> any is missing or unclear. Quote the circular and the manual clause for each
> requirement, say which are covered, which need a change and which have no
> supporting clause in the passages returned, and keep the preview label.
> Don't save anything.

## Other clients

ChatGPT's custom MCP connectors are offered on Business, Enterprise and Edu
workspaces. RegDelta has not been tested with ChatGPT.
