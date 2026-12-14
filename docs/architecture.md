# Architecture

RegDelta compares a dated circular with a particular version of an internal
policy manual, and records a person's decision against the passages behind each
finding.

```mermaid
flowchart LR
    Browser[React web app] -->|/api on loopback| API[FastAPI]
    MCP[MCP client] -->|STDIO| Server[MCP server]
    Server --> API
    Server --> DB
    API --> DB[(PostgreSQL + pgvector)]
    API --> Models[Local embedding and reranking models]
    API -. approved excerpts only .-> Provider[Hosted model]
```

One Python process serves the API. The web app is static and proxies `/api`.
PostgreSQL holds documents, offsets, vectors, assessments, decisions and saved
reports.

## From PDF to indexed document

```mermaid
flowchart LR
    U[Upload] --> W[Parse in a limited subprocess]
    W --> S[Suggest title, number, issuer, dates]
    S --> C[You confirm or correct]
    C --> P[Paragraphs and full text]
    P --> O[Obligations or policy clauses]
    P --> E[Embeddings]
```

The parser reads selectable text only. Suggestions come from patterns in the
first page and are labelled as suggestions; nothing is indexed until you
confirm. A missing issue date stays missing. You can add or fix details later,
and each correction is kept with the old value.

### The offset rule

A circular's `full_text` is built by joining its paragraphs, recording where
each one starts and ends:

```text
full_text[paragraph.char_start : paragraph.char_end] == paragraph.text
```

Every later reference (obligation, citation, finding) is a pair of offsets into
that text, so a quotation can be checked by slicing the string.

## Time

A circular is used for a given date only if it had been issued and was in force:
not yet superseded or rescinded, and past its effective date. A policy manual
must be within its own effective period, and only one version of a manual can
be chosen. When a date is unknown, RegDelta says so and does not fill one in.

A supersession link removes a source only when the replacing circular ties it to
a date: a stated one, "the date of this circular" or "with immediate effect". The
last two take the issue date. Other links are kept for reading but not applied.

## Retrieval

```mermaid
flowchart LR
    Q[Query] --> D[Dense: pgvector cosine]
    Q --> L[Lexical: PostgreSQL full text]
    D --> F[Reciprocal Rank Fusion]
    L --> F
    F --> R[Cross-encoder rerank]
    R --> K[Top results or a refusal]
```

Both searches apply the same date and metadata filters before ranking. Fusion
uses ranks, because cosine distances and `ts_rank_cd` scores are not on
comparable scales. Reranking is slow on a CPU, so the search page defaults to
hybrid without it. In reranked mode a best score under the threshold is reported
as a refusal.

## Assessment

A LangGraph graph with three nodes runs each assessment.

```mermaid
flowchart TD
    Plan[plan_assessment: load obligations] -->|one branch each| Assess[assess_obligation: rank clauses]
    Assess --> Memo[synthesize_memo]
```

For each obligation the worker shortlists clauses from the chosen manuals,
reranks them, and adds neighbouring and cross-referenced clauses so that an
exception next to a rule is not lost. What happens next depends on the mode.

A reranker score below 0.35 means "probably not relevant". Search and Ask refuse
such results. In an assessment, rule-based comparison records an evidence gap
without judging, while AI Auto still shows the model the closest clause, because
a manual often words the same duty very differently. The checks then count a
clause as support only if it shares at least two subject words with the
requirement, and otherwise record an evidence gap. That is a word test and can
be wrong in either direction, which is one reason every finding is reviewed.

- **Rule-based comparison** judges each obligation and clause pair with local
  text rules. It is a demonstration and is labelled as not AI.
- **AI Auto** groups up to four obligations with their clauses into one request
  and asks the hosted model for structured findings. Capacity is reserved in a
  local ledger before anything is sent.

The model's output is a proposal. `validate_compact` accepts a finding only if
its citations refer to passages that were sent, then `claims.py` compares what
the prose says about actors, periods, triggers, exceptions and listed items with
those passages. Wording the sources contradict is dropped and reported; the
summary falls back to the checked facts.

| Finding label | Meaning |
| --- | --- |
| Already covered | The cited clause meets or exceeds the requirement |
| Modified | The clause addresses it but the details differ |
| Conflict | The clause points the other way |
| New requirement | Nothing in the earlier sources asked for this |
| Evidence gap | No supporting clause in the passages reviewed; confirm before acting |

A run stops at its call, token or time limit and keeps what it finished. A
second run for the same scope is refused while one is active, and a run left
unfinished by a restart is marked failed at the next start.

An AI Auto run counts as complete only when every requirement was assessed. A
failed or capped run can be resumed from its page, up to three times. Resume
keeps the checked findings and assesses only the rest. Nothing retries on its
own, so a failing provider can't use up the daily allowance.

## Ask

Ask retrieves circular passages and clauses from the manuals in force on the
chosen date, the same set an assessment may use.

One kind of question is answered without a model. "What must we change to
comply?" takes the circular's requirements (up to twelve), finds manual clauses
for each, and writes one line per requirement from the two documents' wording,
with their exceptions. A figure is ranked only when both sentences put the same
kind of limit on the same action. Otherwise the line says to check the wording.

Other questions go to the hosted model with the retrieved passages. The same
source checks apply to its answer. If the wording goes beyond the passages, the
answer quotes the sources instead.

## Review and reports

A decision, note, proposed wording and action owner belong to a finding and
carry a revision number, so two tabs cannot silently overwrite each other. A
report is rendered on the server from the saved state and stored as an immutable
revision.

## MCP

The MCP server exposes search, documents, assessment and export tools to an AI
client. In this mode the client's own model does the reasoning:
`prepare_assessment` returns a signed bundle of obligations and sources,
`search_policy_evidence` returns clauses inside that scope, and
`submit_assessment` runs the same validation as the hosted path before saving.
`preview_policy_evidence` takes requirements the client read from an attached
file and saves nothing. Every write asks for confirmation, and the optional
public endpoint has no write tools. See [mcp.md](mcp.md) for the tools and
[security.md](security.md) for the boundaries.

## Where to look

| Concern | Code |
| --- | --- |
| Upload, review, correction | `backend/app/services/document_library.py` |
| Extraction | `backend/app/ai/extraction/` |
| Retrieval | `backend/app/ai/retrieval/`, `backend/app/repositories/search.py` |
| Assessment graph | `backend/app/ai/graph/` |
| Source checks | `backend/app/ai/verification/` |
| Provider calls and limits | `backend/app/ai/gateway.py`, `hosted_dispatch.py`, `hosted_ledger.py` |
| Ask | `backend/app/routers/workspace.py` |
| Reports | `backend/app/services/report.py` |
| MCP | `mcp_server/` |
| Web app | `frontend/src/` |

Design decisions are recorded in [decisions/](decisions/).
