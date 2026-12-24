# Limitations

## Scope

- One person on one machine. There are no accounts, roles or hosted deployment.
  The tunnel for a web AI client is a temporary demo, not a way to host it.
- Findings are drafts to help an analyst. They are not legal advice, and a
  recorded decision is a workflow note.
- Reference formats and supersession wording are modelled on SEBI circulars.
  Other regulators' documents can be uploaded, but their relationships may not
  be detected.
- PDFs need selectable text. Scanned pages are rejected, and there is no OCR in
  the upload flow.

## Reading documents

- Not every sentence that imposes a duty is extracted as an obligation. A
  follow-on instruction inside a paragraph may appear only as quoted context.
- Metadata suggestions come from simple patterns over the first page. A layout
  they don't recognise leaves fields blank, and a suggestion can still be wrong.
  Check them.
- Partial supersession is not tracked paragraph by paragraph.
- A replacement that carries no date ("this supersedes the earlier circular") is
  recorded but not applied, so the older circular is still treated as in force.

## Model output

- Hosted analysis can be materially wrong. The source checks are text rules:
  they can miss an error or remove a correct sentence.
- Labels for ambiguous duties can differ between runs.
- "Evidence gap" means no supporting clause was found in the passages reviewed.
  It does not show that the manual lacks the rule.
- Ask sends a selection of passages, not whole documents.
- One requirement that can't be assessed marks the whole AI Auto run failed.
  The checked findings are kept and the run can be resumed.
- A comparison made from text an AI client read in an attached file is a
  preview. RegDelta can't check that the quotes match the file or that nothing
  was missed.
- The direct "what must we change" comparison reads the first twelve
  requirements. It ranks simple figures only, and matches clauses by shared
  words, so a rule worded very differently in the manual can be missed.
- Exceptions are recognised from common wording such as "except", "exempt",
  "need not" and "does not apply". One phrased another way may not stay with its
  requirement.
- Rule-based mode is conservative and often reports a gap where a person would
  see coverage.
- When a circular and a manual state the same figure in different words ("every
  30 days" and "at least once every 30 days"), the finding can say that it is not
  clear which is stricter. A draft sent over MCP may be held for confirmation
  where AI Auto reports the clause as covered.
- A hosted Ask answer for a date before a circular takes effect may rest on the
  internal manual alone. The answer says so, but read which document it cites.
- Hosted Ask is limited to 7,500 tokens a minute, so a second question asked
  within seconds can be refused.
- Large circulars are slow and limited by the free plan's per-minute and daily
  token allowances.

## Evaluation

- The retrieval labels come from the synthetic corpus's own citations. They are
  not human judgements, and they say nothing about real SEBI circulars.
- There is a small set of official SEBI documents, but its relevance labels have
  not been reviewed by a person, so no accuracy is claimed on it.
- Whether findings are supported by their evidence has not had an independent
  human review.
- Passing software tests shows the code does what the tests describe. It does
  not measure whether the analysis is right.

## Performance

- Reranking takes tens of seconds per search on a laptop CPU.
- Long assessments run inside the API process; restarting it fails them.
- Consolidated master circulars hold hundreds of obligations and will usually
  stop at a run limit before finishing.
