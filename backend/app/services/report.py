"""Render the same persisted evidence and review snapshot to HTML or searchable PDF."""

import hashlib
import re
from html import escape
from io import BytesIO
from itertools import groupby
from threading import Lock
from typing import Any

import pymupdf

_IMPACT_LABELS = {"NO_MATCH": "Evidence gap · no supporting clause in the reviewed passages"}


def _impact_label(kind: str) -> str:
    return _IMPACT_LABELS.get(kind, kind.replace("_", " ").title())


class ReportLayoutError(ValueError):
    """The bounded report renderer cannot paginate the complete snapshot."""


_CONTENT_STYLE = """
body { font-family: serif; font-size: 10pt; color: #1c2230; background: #fff; }
p { margin: 0 0 7pt; overflow-wrap: anywhere; }
code { font-family: monospace; }
h1 { font-size: 23pt; margin-bottom: 10pt; }
h2 { font-size: 15pt; margin: 12pt 0 5pt; }
h3 { font-size: 12pt; margin: 10pt 0 5pt; }
a { color: #1c2230; }
.report-label { font-weight: bold; color: #314458; }
table { border-collapse: collapse; margin: 0 0 8pt; width: 100%; }
th, td { border-bottom: 1px solid #d7dce1; padding: 3pt 6pt; text-align: left; }
"""
_PDF_LOCK = Lock()


def _story(snapshot: dict[str, Any], *, wrap_pdf_words: bool = False) -> str:
    def content(value: object) -> str:
        text = str(value)
        if wrap_pdf_words:
            # MuPDF lays out long words separately from ordinary space-delimited prose.
            text = re.sub(r"\S{40}(?=\S)", lambda match: match[0] + "\u200b", text)
        return escape(text).replace("\n", "<br>")

    def heading(text: str, level: int = 2) -> str:
        return f"<h{level}>{content(text)}</h{level}>"

    workspace_origin = snapshot.get("workspace_origin") if wrap_pdf_words else None
    pack_ids = {
        (policy.get("name"), policy.get("version")): policy["id"]
        for policy in snapshot.get("policies", ())
    }

    def paragraph(text: object, route: str | None = None) -> str:
        body = content(text)
        if workspace_origin and route:
            href = escape(workspace_origin + route, quote=True)
            body += f' <a href="{href}">Open source</a>'
        return f"<p>{body}</p>"

    meta = snapshot["assessment"]
    omitted = snapshot.get("source_content_omitted", False)
    provider = meta.get("provider")
    receipts = snapshot.get("hosted_steps", [])
    provider_text = (
        f"Executive summary provider {provider['name']} · {provider['model']}"
        if provider and receipts
        else f"Analysis provider {provider['name']} · {provider['model']}"
        if provider
        else "Hosted attempts recorded below"
        if receipts
        else "Analysis provider unavailable"
    )
    mode = (
        "Local rule-based comparison"
        if provider and provider["deterministic"]
        else "Hosted analysis requested"
        if meta.get("mode") == "auto"
        else "Assessment"
    )
    report = [
        heading("Regulatory impact report", 1),
        '<p class="report-label">'
        f"{content(snapshot['status'])} · {content(snapshot['classification'])}</p>",
        heading(meta["circular_title"] or "Circular"),
        paragraph(
            meta["circular_number"]
            or (
                f"Circular #{meta['circular_id']} · name and number withheld from this export"
                if omitted
                else f"Circular #{meta['circular_id']}"
            )
        ),
        f"<p>As of {content(meta['as_of'] or 'unspecified')} · "
        f"Run <code>{content(meta['run_id'])}</code></p>",
    ]
    policies = snapshot.get("policies") or [
        {
            "id": meta["policy_pack_id"],
            "name": meta["policy_pack_name"],
            "version": meta["policy_pack_version"],
            "sha256": snapshot["policy_sha256"],
            "organization": snapshot.get("organization"),
        }
    ]
    for policy in policies:
        report.append(
            paragraph(
                f"Policy scope #{policy['id']} · name and version withheld from this export"
                if omitted and not policy["name"]
                else f"Policy scope {policy['name'] or ('#' + str(policy['id']))}"
                f" · Version {policy['version'] or 'unrecorded'}"
            )
        )
        if policy.get("organization"):
            report.append(paragraph(f"Organization {policy['organization']}"))
        report.append(paragraph(f"Policy text SHA-256 {policy['sha256'] or 'unavailable'}"))
    if snapshot.get("circular_version"):
        report.append(paragraph(f"Circular source version {snapshot['circular_version']}"))
    if "circular_issue_date" in snapshot:
        report.extend(
            [
                paragraph(f"Issued {snapshot['circular_issue_date'] or 'date unrecorded'}"),
                paragraph(f"Effective {snapshot['circular_effective_date'] or 'date unrecorded'}"),
            ]
        )
    if snapshot.get("source_url"):
        report.append(paragraph(f"Official source {snapshot['source_url']}"))
    report.extend(
        [
            paragraph(f"Circular SHA-256 {snapshot['circular_sha256'] or 'unavailable'}"),
            paragraph(f"Completed {meta['completed_at'] or 'pending'} · {mode}"),
            paragraph(provider_text),
            heading("Executive summary"),
            paragraph(
                snapshot["memo"]
                or (
                    "Summary omitted for export privacy."
                    if omitted
                    else "No executive summary was available for this revision."
                )
            ),
        ]
    )
    if meta.get("status_detail"):
        report.append(paragraph(meta["status_detail"]))
    counts = meta["counts"]
    impact_rows = "".join(
        f"<tr><td>{content(_impact_label(kind))}</td><td>{count}</td></tr>"
        for kind, count in counts.get("by_impact", {}).items()
    )
    report.extend(
        [
            heading("Impact and coverage"),
            paragraph(
                f"{counts['total']} findings across {counts['assessed_obligations']} of "
                f"{meta['obligation_count']} obligations."
            ),
            '<table aria-label="Impact counts"><thead><tr><th>Impact</th><th>Findings</th></tr>'
            f"</thead><tbody>{impact_rows}</tbody></table>"
            if impact_rows
            else paragraph("Impact counts unavailable."),
            heading("Findings and review"),
        ]
    )
    findings = sorted(snapshot["findings"], key=lambda finding: finding["obligation_id"])
    if not findings:
        report.append(paragraph("No findings were available for this revision."))
    for obligation_id, related in groupby(findings, key=lambda finding: finding["obligation_id"]):
        report.append(heading(f"Obligation {obligation_id}"))
        related = list(related)
        if requirement := related[0].get("obligation_text"):
            report.append(paragraph(f"Requirement · {' '.join(requirement.split())}"))
        for finding in related:
            clause = (
                f"Policy clause {finding['clause_number']}"
                if finding.get("clause_number")
                else f"Policy clause #{finding['policy_clause_id']}"
                if finding["policy_clause_id"] is not None
                else "No supporting clause"
            )
            # A manual is named only where there is more than one to tell apart.
            if len(policies) > 1 and finding.get("policy_pack_id") is not None:
                names = {policy["id"]: policy["name"] for policy in policies}
                pack = finding["policy_pack_id"]
                clause = f"{names.get(pack) or f'Policy #{pack}'} · {clause}"
            report.extend(
                [
                    heading(f"Finding {finding['id']} · {clause}", 3),
                    paragraph(_impact_label(finding["impact_type"])),
                    paragraph(f"Review {finding['analyst_decision'].lower()}"),
                ]
            )
            if finding.get("clarification_requested"):
                report.append(paragraph("Analyst requested clarification."))
            if finding.get("rationale"):
                report.append(paragraph(finding["rationale"]))
            if finding.get("regulatory_deadline"):
                offset = finding.get("regulatory_deadline_span")
                location = f" · source characters {offset[0]}–{offset[1]}" if offset else ""
                report.append(
                    paragraph(
                        "Source-stated deadline or trigger · "
                        f"{' '.join(finding['regulatory_deadline'].split())}"
                        f"{location}"
                    )
                )
                if finding.get("source_deadline"):
                    report.append(
                        paragraph(f"Recorded regulatory date · {finding['source_deadline']}")
                    )
            for key, label in (
                ("regulatory_retention", "Source-stated retention period"),
                ("regulatory_condition", "Source-stated exception or condition"),
            ):
                for phrase in finding.get(key, []):
                    report.append(paragraph(f"{label} · {' '.join(phrase.split())}"))
            if finding.get("target_date"):
                report.append(paragraph(f"Analyst target · {finding['target_date']}"))
            if finding.get("action_closed") or finding.get("action_assignee"):
                action_status = "Action closed" if finding.get("action_closed") else "Action open"
                assignee = finding.get("action_assignee")
                report.append(
                    paragraph(f"{action_status} · {assignee}" if assignee else action_status)
                )
            proposed = finding.get("proposed_text") or finding.get("draft_recommendation")
            if proposed:
                report.append(paragraph(f"Proposed draft · {proposed}"))
            if finding.get("notes"):
                report.append(paragraph(f"Analyst notes · {finding['notes']}"))
            for label, key, origin, ref in (
                ("Circular", "circular", "obligation", finding["circular_id"]),
                ("Policy clause", "clause", "clause", finding["policy_clause_id"]),
            ):
                start, end = finding[f"{key}_span_start"], finding[f"{key}_span_end"]
                offset, text = finding.get(f"{origin}_char_start"), finding.get(f"{origin}_text")
                if start is None or end is None or start >= end or ref is None:
                    continue
                if key == "circular" and finding.get("circular_context_only"):
                    label = "Circular obligation"
                page = finding.get("page_number") if key == "circular" else None
                page_label = f" · page {page}" if page is not None else ""
                source = f"{label} #{ref}{page_label} · source characters {start}–{end}"
                if key == "circular" and (quote := finding.get("regulatory_context_quote")):
                    if end - start == len(quote):
                        source += f" · {quote}"
                elif (
                    offset is not None and text and 0 <= start - offset < end - offset <= len(text)
                ):
                    source += f" · {text[start - offset : end - offset]}"
                if key == "circular":
                    route = f"/circulars/{ref}?evidence={start}:{end}"
                elif finding.get("policy_pack_id") is not None:
                    route = f"/documents/policies/{finding['policy_pack_id']}#clause-{ref}"
                else:
                    route = None
                report.append(paragraph(source, route))
            for ref in finding.get("additional_policy_evidence", []):
                pack_id = ref.get("policy_pack_id") or pack_ids.get(
                    (ref["policy_name"], ref["policy_version"])
                )
                route = (
                    f"/documents/policies/{pack_id}#clause-{ref['clause_id']}"
                    if pack_id is not None
                    else None
                )
                label = (
                    "Historical policy clause"
                    if ref.get("historical")
                    else "Supporting policy clause"
                )
                report.append(
                    paragraph(
                        f"{label} {ref['clause_number']} · {ref['policy_name']} · "
                        f"Version {ref['policy_version']} · "
                        f"Source characters {ref['start']}–{ref['end']} · "
                        f"{ref['text']}",
                        route,
                    )
                )
            for ref in finding.get("prior_regulatory_evidence", []):
                report.append(
                    paragraph(
                        f"Prior regulation {ref['number']} · source characters "
                        f"{ref['start']}–{ref['end']} · {ref['text']}",
                        f"/circulars/{ref['circular_id']}?evidence={ref['start']}:{ref['end']}",
                    )
                )
    if receipts:
        report.append(heading("Hosted attempts"))
        for step in receipts:
            for receipt in step["receipts"]:
                details = [
                    f"Step {step['seq']} · {step['node'].replace('_', ' ')}",
                    f"{receipt['provider']} · {receipt['model']}",
                    receipt["outcome"].replace("_", " "),
                ]
                if receipt.get("http_status") is not None:
                    details.append(f"HTTP {receipt['http_status']}")
                if receipt.get("upstream_request_id"):
                    details.append(f"Receipt {receipt['upstream_request_id']}")
                if receipt.get("tokens_in") is not None and receipt.get("tokens_out") is not None:
                    details.append(
                        f"{receipt['tokens_in']} input / {receipt['tokens_out']} output tokens"
                    )
                else:
                    details.append("Provider usage unknown")
                if receipt["transport"] == "test_transport":
                    details.append("Controlled transport")
                if step.get("validation"):
                    details.append(f"Validation {step['validation']}")
                if step.get("quota_wait_seconds") is not None:
                    details.append(f"Quota wait {step['quota_wait_seconds']:.2f} s")
                report.append(paragraph(" · ".join(details)))
    report.extend(
        [
            heading("Scope and limitations"),
            paragraph(
                ("Assessment" if snapshot.get("format") == 3 else "Local assessment")
                + " for analyst review. Located quotes establish source text and "
                "require review for interpretation, applicability and claim support."
            ),
            paragraph(
                "Private source names, excerpts, analysis and analyst targets omitted."
                if omitted
                else "Review the source and assessment information before sharing."
            ),
            paragraph(
                "Analyst notes, analyst draft text and action owners included."
                if snapshot.get("format") == 3 and snapshot["include_notes"]
                else "Analyst notes, analyst draft text and action owners omitted from this export."
                if snapshot.get("format") == 3
                else "Analyst notes and analyst draft text included."
                if snapshot["include_notes"]
                else "Analyst notes and analyst draft text omitted from this export."
            ),
        ]
    )
    return "".join(report)


def render_html(snapshot: dict[str, Any]) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Regulatory impact report</title>"
        f"<style>{_CONTENT_STYLE}"
        "body { box-sizing: border-box; max-width: 50rem; color-scheme: light; "
        "font-size: 1rem; margin: 0 auto; padding: clamp(1rem, 4vw, 2.5rem); }"
        "</style></head><body><main>"
        f"{_story(snapshot)}</main></body></html>"
    )


def render_pdf(snapshot: dict[str, Any], report_id: str) -> bytes:
    # PyMuPDF requires single-threaded access within this process.
    with _PDF_LOCK:
        return _render_pdf(snapshot, report_id)


def _render_pdf(snapshot: dict[str, Any], report_id: str) -> bytes:
    paper = pymupdf.paper_rect("a4")
    content_box = paper + (44, 55, -44, -50)
    story = pymupdf.Story(html=_story(snapshot, wrap_pdf_words=True), user_css=_CONTENT_STYLE)
    buf = BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    positions = []
    try:
        for page_num in range(1, 201):
            device = writer.begin_page(paper)
            more, _filled = story.place(content_box)
            if snapshot.get("workspace_origin"):
                story.element_positions(
                    lambda position: positions.append(position), {"page_num": page_num}
                )
            story.draw(device)
            writer.end_page()
            if not more:
                break
        else:
            raise ReportLayoutError("The report exceeds the 200-page export limit.")
    finally:
        writer.close()
    with pymupdf.open(stream=buf.getvalue(), filetype="pdf") as doc:
        if positions:
            pymupdf.Story.add_pdf_links(doc, positions)
        for i, page in enumerate(doc):
            page.insert_text(
                (44, 30),
                "REGDELTA  |  REGULATORY IMPACT REPORT",
                fontsize=8,
                color=(0.34, 0.38, 0.43),
            )
            page.insert_text(
                (44, paper.height - 26),
                f"RegDelta  |  {report_id}  |  {i + 1}/{doc.page_count}",
                fontsize=8,
                color=(0.34, 0.38, 0.43),
            )
        pdf_id = hashlib.sha256(report_id.encode()).hexdigest()[:32]
        doc.xref_set_key(-1, "ID", f"[<{pdf_id}><{pdf_id}>]")
        return doc.tobytes(garbage=3, deflate=True, no_new_id=True, reproducible=True)
