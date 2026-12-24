# RegDelta

RegDelta helps a compliance analyst work out what a new circular changes. You give it a regulatory circular and your internal policy manual. It pulls out each requirement, finds the policy clause that deals with it, says whether the clause covers it, differs from it or is missing, and drafts the wording to change. A finding quotes the circular and the manual clause it relies on, or says that no supporting clause was found. Nothing counts as decided until the analyst accepts or rejects it.

It runs on your own machine, for one user. All the sample documents are fictional.

![An assessment with one finding open beside its source passages](docs/screenshots/assessment.png)

The assessment above was submitted over MCP by a scripted test client, then opened in the web app for review. An AI client connected over MCP goes through the same tools and checks.

## Videos

<!-- VIDEO LINKS: replace each "link to be added" below once the edits are published. -->

| Video | Link |
| --- | --- |
| Overview, about 2 minutes | _link to be added_ |
| Architecture and full walkthrough, about 6 minutes | _link to be added_ |

## What it does

1. **Upload** a circular or a policy manual as a PDF.
2. **Confirm** the details read from it (title, number, issue date, effective date). Anything the parser can't read with confidence is left blank for you to fill in.
3. **Compare** the circular with the manual versions in force on a date you choose.
4. **Review** each requirement beside its source text, edit the proposed wording, and accept it, reject it or ask for clarification. A "Saved" line appears once the database has the change.
5. **Assign** an owner and target date to each change or gap.
6. **Ask** questions about the indexed documents, with the passages behind each answer.
7. **Export** a PDF report, with or without the source text. The preview is live; each saved PDF revision is a fixed copy, marked when decisions have changed since.

The same workspace can also be used from an AI client through an [MCP server](#using-regdelta-from-an-ai-client).

## Getting started

### What you need

- Linux (the launcher uses `flock`, `setsid` and `ss`)
- Docker with Compose
- Python 3.11 and Node 20 or 22+
- About 5 GB of free disk for the locked packages, the database image and two models
- Optional: a free [Groq](https://console.groq.com/keys) API key for AI Auto

### From a new clone

```bash
./scripts/demo setup             # locked Python and Node packages
./scripts/demo prepare-models    # two pinned models, about 1.2 GB
./scripts/demo configure-ai groq # optional; asks for the key with hidden input
./scripts/demo start synthetic demo
```

Open <http://127.0.0.1:5194>. The first start creates a PostgreSQL container and applies the migrations.

The key is stored outside the repository in your configuration directory, readable only by you, and is passed only to the API process.

### Models

| Model | Used for | Runs | Pinned to |
| --- | --- | --- | --- |
| `BAAI/bge-small-en-v1.5` | Embeddings | Locally, on CPU | Commit `5c38ec7c` |
| `BAAI/bge-reranker-base` | Reranking | Locally, on CPU | Commit `2cfc18c9` |
| `openai/gpt-oss-120b` | AI Auto and written Ask answers | On Groq, optional | Provider's current version |

`prepare-models` downloads the two local models from Hugging Face, and RegDelta refuses any other repository or commit. Without a Groq key you still have search, retrieval-only Ask, the rule-based comparison, review and reports.

### Database

`start` creates the database for you: a `pgvector/pgvector:pg16` container with its own volume and a generated password, migrated to the current schema with Alembic. Each workspace has its own. [docs/operations.md](docs/operations.md) shows how to back one up.

### Once it's set up

```bash
./scripts/demo start synthetic demo
./scripts/demo status synthetic demo
./scripts/demo stop synthetic demo    # keeps every upload, finding and review
```

`demo` is just the workspace's name. There are three kinds of workspace:

| Kind | Holds | Hosted model | Web port |
| --- | --- | --- | --- |
| `synthetic` | Documents you upload | Only for PDFs you mark as fictional or public | 5194 |
| `private` | Documents you upload | Never | 5173 |
| `sample` | A generated corpus of 60 fictional circulars | Never for uploads | 5173 |

[docs/operations.md](docs/operations.md) covers other ports, backups and troubleshooting.

## Try it

`data/demo/` holds a fictional circular and a fictional building safety manual.

1. Open **Documents**, then **Internal policies**, and select **Upload policy**. Pick `harborlight_policy.pdf`, tick the box saying it is fictional, and select **Review extracted text**. Check the details and select **Confirm and index**.
2. Do the same from **Circulars** with **Upload circular** and `harborlight_circular.pdf`.
3. Select **Open circular and assess**, tick the manual, keep today's date (any date from 1 December 2026 works), choose **AI Auto** and start.

With AI Auto you should see four findings:

| Requirement in the circular | What the manual says | Expected finding |
| --- | --- | --- |
| Inspect emergency lighting every 30 days | Every 14 days | Covered: the manual is stricter |
| Report evacuation incidents within 12 hours; drills exempt | Within 24 hours; drills exempt | Modified, and the draft keeps the drill exemption |
| Keep inspection records for 5 years | Nothing | Evidence gap |
| Corrective action plan within 7 days | The same | Covered |

Model output can vary between runs, so read the quotes, not only the label.

Without a key, choose **Rule-based comparison**. It is a word-matching demo and much weaker: on these files it finds the 24 to 12 hour change and leaves the other three as evidence gaps for you to check by hand.

Then accept or reject each finding, open the **action tracker** from **Reports** to assign owners, and save a PDF revision. If you change a decision afterwards, that revision is listed as older. Save a new one to include the change.

To try **Ask**, open the circular, select **Ask about this circular**, and try:

- Do scheduled drills need reporting?
- What changes must we make to comply?
- How long must we retain inspection records?

To rebuild the two PDFs, run `python scripts/make_demo_documents.py`.

![The action tracker](docs/screenshots/actions.png)

## How it works

```mermaid
flowchart LR
    PDF[PDF upload] --> Parse[Parse in a<br/>limited subprocess]
    Parse --> Confirm[Analyst confirms<br/>details]
    Confirm --> Index[(PostgreSQL<br/>text, vectors, FTS)]
    Index --> Retrieve[Hybrid retrieval<br/>+ reranking]
    Retrieve --> Graph[Assessment graph<br/>one branch per requirement]
    Graph --> Verify[Check quotes, figures<br/>and dates]
    Verify --> Review[Analyst review]
    Review --> Report[PDF report]
    Client[AI client] <-->|MCP| Server[MCP server]
    Server --> Retrieve
    Server --> Verify
```

A few ideas do most of the work.

**Offsets instead of copies.** Each stored passage keeps its character positions in the source document. A quote in a finding has to be found again at a real position, or the finding is marked as failed.

**Two kinds of search.** Meaning-based search (`bge-small-en-v1.5` vectors in pgvector) and word-based search (PostgreSQL full-text) are merged with reciprocal rank fusion. A cross-encoder (`bge-reranker-base`) then reorders the best candidates.

**Dates decide what counts.** An assessment has an "as of" date. Circulars that weren't issued yet or fall outside their effective period are left out, and so is one that a later circular replaces from a stated date ("with effect from 1 March", "with immediate effect"). A replacement with no date is recorded but not applied. If an assessment needs a date the documents don't give, RegDelta asks for it.

**The model proposes, code checks.** The hosted model (`gpt-oss-120b` on Groq's free plan) sees only the passages retrieved for each requirement. Its output is validated against a schema and then against the sources: quotes must exist, figures, periods and dates must appear in the documents or their confirmed details, and an exception in the circular can't silently disappear from a draft. Clause numbers and circular references are read as names, so "clause 4.2" is not treated as a figure, while "4.2 hours" is. One Ask question skips the model altogether: "what must we change to comply?" is answered requirement by requirement from the two documents' own wording.

[docs/architecture.md](docs/architecture.md) goes through each stage with diagrams.

### Design decisions

| Decision | Why | Cost |
| --- | --- | --- |
| pgvector in PostgreSQL, not a separate vector database | Text, vectors, dates and supersession links can be filtered in one query | Would need rethinking well before millions of passages |
| PostgreSQL full-text search, not Elasticsearch | One service to run | `ts_rank_cd` is a simpler ranking than BM25 |
| LangGraph for the assessment | An explicit graph with per-requirement branches and hard limits on calls, tokens and time | An extra dependency for a fairly small graph |
| Local embedding and reranking models | Free, and documents don't leave the machine to be searched | Reranking is slow on a laptop CPU |
| Hybrid without reranking as the search default | Answers in well under a second | Lower ranking quality until you switch reranking on |
| Excerpts, not whole documents, to the hosted model | Less exposure and fewer tokens | A clause that retrieval misses can't be judged, which is why a miss is called an evidence gap |
| A rule-based mode | Tests and a demo that need no key or network | It understands very little |
| Saved reports are stored snapshots | A report that was shared can't change underneath the reader | You have to save a new revision after changing a decision |

Short records of the first four are in [docs/decisions](docs/decisions).

## How far to trust it

The checks above catch invented quotes, unsupported figures and some dropped exceptions. They can't tell whether an interpretation is right.

- It is not legal advice and not a certification of compliance. "Accept" records that the analyst agrees with a finding.
- The figure check compares numbers, units and dates, not meaning. A real figure attached to the wrong duty can pass it, and a date written in an unusual form can be refused.
- "Older" on a saved revision tracks decisions and clarification requests, not later edits to notes or draft wording.
- The quality of AI findings has not been measured against expert judgement. I have checked them by hand on a few fictional document pairs.
- "Evidence gap" means no supporting clause was found in the passages reviewed.
- A requirement that can't be assessed marks the whole AI Auto run as failed. Checked findings are kept and the run can be resumed.
- No OCR: a scanned PDF with no text layer is rejected. Uploads are limited to 10 MB and 80 pages.
- There are no user accounts. The app listens only on `127.0.0.1`.
- The free hosted plan has per-minute and daily limits.

More in [docs/limitations.md](docs/limitations.md) and [docs/security.md](docs/security.md).

## Using RegDelta from an AI client

The [MCP](https://modelcontextprotocol.io) server lets a client such as Claude search the library, read requirements and compare them with the manuals you name. In this case the client's model does the reasoning and RegDelta checks what it sends back.

Register it with Claude Code over STDIO, with the workspace already running:

```bash
claude mcp add --transport stdio regdelta -- /absolute/path/to/RegDelta/scripts/demo mcp synthetic demo
```

| Tools | What they do | Saves anything? |
| --- | --- | --- |
| `list_documents`, `search_circulars`, `get_obligations`, `as_of_lookup` | Read the library, optionally as of a date | No |
| `prepare_assessment`, `search_policy_evidence` | Give the client the requirements and the chosen manuals' clauses | No |
| `preview_policy_evidence` | Compare text the client read from an attached file | No |
| `get_assessment_status`, `get_assessment` | Read saved assessments | No |
| `submit_assessment`, `export_report` | Save a checked draft, or a PDF report | Yes, after you confirm |
| `start_assessment`, `import_document`, `publish_document` | Run RegDelta's own AI assessment, or add a fictional PDF | Yes, after you confirm |

A prompt to try after the walkthrough above:

> Use the regdelta tools. Find the Harborlight circular, prepare an assessment against the Harborlight manual as of today, check the evidence for each requirement, and submit your draft. Then export a redacted report.

Writes use MCP elicitation, so a client without it can read but not change anything. A submitted draft appears in the web app marked as coming from an external client, with no decision recorded, and the model name the client reports is stored as unverified.

**Over HTTP.** The server can also listen on `127.0.0.1:8064` with a one-hour token scoped to read, draft or manage (`mcp-token`, `mcp-http`, `mcp-revoke`). For a web client there is a temporary tunnel setup that exposes only the read tools of a separate demo workspace. I have tested that server on this computer only; the connection from Claude on the web itself is not verified yet.

**Attached files.** Claude's custom connectors can't pass a file to a tool. For a result tied to the real document, upload the PDF in the web app first. For a quick look at an attached circular, the client can send the requirements it read to `preview_policy_evidence`; the result is labelled as client-extracted and unverified, and nothing is saved.

ChatGPT offers custom MCP connectors on Business, Enterprise and Edu workspaces. I haven't tested RegDelta with it.

Setup for each transport, the full tool table and error messages are in [docs/mcp.md](docs/mcp.md). The passages these tools return go to whatever model your client uses.

## Results

Retrieval was measured on 120 queries over a corpus of 300 generated circulars, on an i5-5300U laptop (15 October 2026):

| Mode | Recall@10 | MRR@10 | Median time per query |
| --- | ---: | ---: | ---: |
| Vector only | 0.250 | 0.074 | 48 ms |
| Full-text only | 0.658 | 0.353 | 5 ms |
| Hybrid | 0.650 | 0.388 | 47 ms |
| Hybrid + reranking | 0.758 | 0.545 | 56 s |

Reranking helps clearly. Fusing vectors with full-text did not beat full-text alone on this corpus, mostly because generated circulars look very alike to a small embedding model. The reranked mode also refused all 15 out-of-scope questions in the test set and none of the 135 answerable ones.

The labels come from citations the corpus generator wrote, so these numbers compare configurations on one fixed corpus. They say nothing about accuracy on real regulations. [docs/evaluation.md](docs/evaluation.md) has the method and [docs/evaluation-results.md](docs/evaluation-results.md) the full tables.

The rule-based extractor finds all 132 obligations planted in 30 generated circulars. Its patterns and the generator's templates describe the same sentences, so treat that as a regression test.

## What has been checked

The application code was last qualified on 23 December 2026, at commit `45490bf`.

| Area | How it was checked |
| --- | --- |
| Backend, MCP server and frontend | 763 backend tests (1 skipped) and 19 MCP tests passed locally. The backend, frontend, browser and retrieval-gate jobs passed in [CI](https://github.com/afnanadil2007-design/RegDelta/actions/runs/51362751248) |
| Upload, search, timeline, review and PDF reports | Used by hand in the running app, with fictional documents. The action tracker was viewed, but saving an owner was not tried by hand |
| AI Auto and hosted Ask on Groq | A few live runs on two fictional document pairs, with the expected findings written down first. One wrong Ask answer was found and fixed |
| MCP over STDIO | All 14 tools called from a scripted client, and a real session in Claude Code |
| MCP over HTTP on this computer | Token, origin and scope checks |

These have **not** been qualified:

- Claude on the web through a tunnel, Claude Desktop and ChatGPT as MCP clients.
- Cloudflare Workers AI as the hosted provider. The code has a profile for it, but it has not been run with a real account.
- Real regulations or policies, scanned PDFs, large document sets, or more than one user.

Passing tests show that the code does what the tests describe, not that an analysis is correct.

## Development and tests

For working on the code with auto-reload, use the Make targets. They have their own database settings, read from `.env`:

```bash
cp .env.example .env   # choose free ports
make setup db seed
make dev-api           # terminal 1
make dev-web           # terminal 2, http://127.0.0.1:5173
```

Checks:

```bash
make check       # ruff, mypy, backend tests, frontend lint, types, tests and build
POSTGRES_DB=regdelta_test PYTHONPATH=backend:. python -m pytest mcp_server/test_server.py
make e2e-db e2e  # Playwright against the real API and a disposable database
make eval-gate   # fails if hybrid retrieval gets worse on the CI corpus
make eval        # the full retrieval evaluation; takes hours on a laptop
```

CI runs all of these except `make eval` on pull requests and pushes to `main`.

See [What has been checked](#what-has-been-checked) for the latest results.

## Repository layout

```text
backend/       FastAPI app: routers, services, repositories, models, Alembic migrations, tests
  app/ai/      extraction, retrieval, assessment graph, verification, provider gateway
frontend/      React and TypeScript web app, unit tests, Playwright tests
ingestion/     synthetic corpus generator and the ingestion pipeline
evaluation/    retrieval, extraction and refusal suites, results and baseline
mcp_server/    MCP tools, permissions and confirmations
scripts/       the demo launcher and the demo PDF generator
data/          demo documents, synthetic corpus, real-source manifest
docs/          architecture, MCP, evaluation, security, operations, limitations, decisions
```

Built with FastAPI, SQLAlchemy 2 (async, psycopg 3), Alembic, PostgreSQL 16 with pgvector, sentence-transformers, LangGraph, FastMCP, React 18, Vite, TanStack Query and Tailwind. [DESIGN.md](DESIGN.md) and [PRODUCT.md](PRODUCT.md) describe the interface and what it is for.

## What this project exercises

It brings together several parts of an AI and data science degree in one system: information retrieval and its metrics, embeddings and reranking, using a language model under constraints and checking its output, database design with time-dependent data, and evaluating a system honestly, including saying which parts haven't been measured.

## Licence

MIT, see [LICENSE](LICENSE). The bundled fonts (Charis SIL, Public Sans) are under the SIL Open Font License. Official SEBI documents, if you fetch them, come from sebi.gov.in and are not part of this repository.
