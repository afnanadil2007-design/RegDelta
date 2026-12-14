# Security and data handling

RegDelta is a single-user tool that runs on your own machine. It has no user
accounts, and it has not had an independent security audit. Don't put
confidential documents into it without reviewing it yourself first. The one
supported way to reach it from outside is the temporary, read-only MCP demo
described below.

## What stays local

The API, the web app and PostgreSQL bind to `127.0.0.1`. Embedding and
reranking models run on the CPU. Each demo workspace has its own database and
uploaded files, and there are three kinds:

| Workspace | What it is for | Can excerpts leave the machine? |
| --- | --- | --- |
| `sample` | The seeded fictional corpus. Uploads are blocked. | Synthetic corpus only, if AI is configured |
| `private` | Your own documents. | No |
| `synthetic` | Uploading fictional PDFs or verified public SEBI circulars. | Only for documents you approve one by one |

## The hosted model

AI Auto and Ask send selected excerpts to one provider (Groq by default). The
key is stored by `./scripts/demo configure-ai` in a file readable only by you,
outside the project directory. Only the API process receives it.

Before each request the server checks the workspace mode and that every source
document is still approved. The provider host is fixed, redirects are not
followed and system proxy settings are ignored. A local ledger counts tokens
against the free-plan limits.

## Uploads

A PDF is checked for name, type, size (10 MB), page count (80) and text length,
then parsed in a separate process with memory, CPU-time and wall-clock limits.
Nothing is indexed until you confirm its details.

## Untrusted text

Uploaded documents can contain anything, including instructions aimed at a
model. RegDelta treats their text as evidence only. The model has no tools that
write: it returns a structured proposal, and the server accepts a citation only
if it points at a passage that was actually sent. Figures and periods in the
prose are compared with the cited text, and wording that goes further than the
sources is replaced with quotations. These checks reduce wrong answers. They
don't prove an interpretation is right, so every finding waits for your
decision.

## MCP

Every action that writes (import, publish, start or submit an assessment,
export a report) asks the client to confirm it, then checks permission and the
source documents again before acting.

Streamable HTTP is off unless you start it. It listens on `127.0.0.1`, needs a
random token that expires after an hour, checks `Host`, refuses browser
`Origin` headers and limits request size. Read, draft and manage are separate
scopes. Stopping the workspace, or `mcp-revoke`, ends the token at once.

For the [web client demo](mcp.md#a-temporary-connection-from-claude-on-the-web)
you can name one public hostname for a tunnel. That works only for a workspace
whose name starts with `remote`. The write tools are then removed, write
permission is refused whatever the token says, only indexed documents are
listed, and browser requests are accepted from Claude's origins alone. The
tunnel provider terminates TLS and can read the traffic.

## Reports

Exports leave out source excerpts and analyst notes unless you ask for them.
A saved report is a fixed revision: later review changes don't alter it.

## Dependencies

On 14 December 2026, `npm audit` reported no advisories for the frontend lock
and `pip-audit` reported none for `backend/requirements.lock`. The CPU build of
PyTorch isn't on PyPI, so its base version (2.14.1) was checked separately.
These results describe published advisories on that date and will age.
