"""Verify report redaction, evidence and revision stability on the HTTP route."""

from datetime import UTC, date, datetime
from unicodedata import normalize
from uuid import UUID

import pymupdf
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.db.models.assessment import AgentRun, AgentStep, Assessment, Finding, ReportRevision
from app.db.models.corpus import Circular, Obligation, Paragraph
from app.db.models.enums import (
    AnalystDecision,
    AssessmentStatus,
    ImpactType,
    QuoteStatus,
    StepStatus,
)
from app.db.models.policy import PolicyClause, PolicyPack
from app.db.session import get_sessionmaker
from app.main import create_app


@pytest.mark.asyncio
async def test_private_report_share_preview_and_pdf_use_same_pinned_redactions(
    migrated_database: str,
) -> None:
    private_text = "Private evidence café ₹: submissions due 31 March 2025."
    long_text = "Wide text " + "W" * 1000 + " END_LONG_TOKEN"
    unsafe_markup = '<img src="https://example.invalid/resource">'
    async with get_sessionmaker()() as db:
        circular = Circular(
            circular_number="RD-PRIVATE-TEST-REPORT",
            title="Confidential circular title",
            full_text=private_text,
            issue_date=date(2025, 2, 4),
            source_url="synthetic://tests/report-circular",
        )
        primary = PolicyPack(name="Synthetic primary policy", version="1.1", is_synthetic=True)
        pack = PolicyPack(name="Confidential policy title", version="1.0", is_synthetic=False)
        db.add_all([circular, primary, pack])
        await db.flush()
        paragraph = Paragraph(
            circular_id=circular.id,
            order_index=0,
            page_number=2,
            char_start=0,
            char_end=len(private_text),
            text=private_text,
        )
        clause = PolicyClause(
            policy_pack_id=primary.id,
            clause_number="M.1",
            order_index=0,
            text=private_text,
            char_start=0,
            char_end=len(private_text),
        )
        exception_text = "Confidential exception applies after manual approval."
        exception = PolicyClause(
            policy_pack_id=pack.id,
            clause_number="E.2",
            order_index=1,
            text=exception_text,
            char_start=40,
            char_end=40 + len(exception_text),
        )
        run = Assessment(
            run_id=UUID("5ec4e7cc-4692-419d-8add-ff35a4f36a16"),
            circular_id=circular.id,
            policy_pack_id=pack.id,
            as_of_date=date(2025, 2, 5),
            status=AssessmentStatus.COMPLETED,
            completed_at=datetime(2025, 2, 5, tzinfo=UTC),
            memo="Confidential summary",
            analysis={"mode": "auto", "policy_pack_ids": [primary.id, pack.id]},
        )
        db.add_all([paragraph, clause, exception, run])
        await db.flush()
        obligation = Obligation(
            circular_id=circular.id,
            paragraph_id=paragraph.id,
            text=private_text,
            deadline="31 March 2025",
            char_start=0,
            char_end=len(private_text),
        )
        db.add(obligation)
        await db.flush()
        finding = Finding(
            assessment_id=run.id,
            obligation_id=obligation.id,
            policy_clause_id=clause.id,
            rationale=f"Confidential rationale. {unsafe_markup}\n"
            + ("café ₹ contract " * 1000)
            + long_text,
            impact_type=ImpactType.MODIFIED,
            quote_status=QuoteStatus.VERIFIED,
            circular_span_start=0,
            circular_span_end=len(private_text),
            clause_span_start=0,
            clause_span_end=len(private_text),
            analyst_decision=AnalystDecision.ACCEPTED,
            review={
                "notes": "Confidential analyst note",
                "target_date": "2025-03-23",
                "revision": 1,
            },
            analysis={
                "policy_evidence": [
                    {"clause_id": clause.id, "start": 0, "end": len(private_text)},
                    {"clause_id": exception.id, "start": 40, "end": 40 + len(exception_text)},
                ]
            },
        )
        db.add(finding)
        db.add(
            Finding(
                assessment_id=run.id,
                obligation_id=obligation.id,
                impact_type=ImpactType.NO_MATCH,
                rationale="No policy clause is paired with this obligation.",
                quote_status=QuoteStatus.NOT_APPLICABLE,
                analyst_decision=AnalystDecision.ACCEPTED,
            )
        )
        agent = AgentRun(
            assessment_id=run.id, graph_version="fixture", status=AssessmentStatus.FAILED
        )
        db.add(agent)
        await db.flush()
        db.add(
            AgentStep(
                agent_run_id=agent.id,
                seq=1,
                node="hosted_comparison",
                status=StepStatus.ERROR,
                outputs={
                    "receipts": [
                        {
                            "provider": "groq",
                            "model": "openai/gpt-oss-120b",
                            "transport": "test_transport",
                            "outcome": "rate_limited",
                            "http_status": 429,
                            "upstream_request_id": "test-rate-limit",
                        },
                        {
                            "provider": "cloudflare",
                            "model": "@cf/openai/gpt-oss-120b",
                            "transport": "test_transport",
                            "outcome": "success",
                            "http_status": 200,
                            "upstream_request_id": "test-backup-ok",
                            "tokens_in": 65,
                            "tokens_out": 42,
                        },
                    ],
                },
            )
        )
        await db.commit()
        run_id, finding_id = run.run_id, finding.id

    path = f"/api/assessments/{run_id}"
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        detail = (await client.get(path)).json()
        assert detail["provider"] is None
        assert [item["name"] for item in detail["attempted_providers"]] == ["groq", "cloudflare"]
        (support,) = detail["findings"][0]["additional_policy_evidence"]
        assert support["clause_number"] == "E.2"
        assert support["policy_version"] == "1.0"
        assert support["text"] == exception_text
        step = (await client.get(f"{path}/steps")).json()[0]
        assert step["receipts"][0]["http_status"] == 429
        assert step["receipts"][1]["tokens_out"] == 42
        decision_path = f"/api/assessments/findings/{finding_id}/decision"
        close = {"decision": "ACCEPTED", "revision": 1, "action_closed": True}
        assert (await client.post(decision_path, json=close)).status_code == 409
        close["action_assignee"] = "Confidential action owner"
        saved_action = await client.post(decision_path, json=close)
        assert saved_action.status_code == 200, saved_action.text
        assert saved_action.json()["action_closed"] is True
        assert (await client.post(decision_path, json=close)).status_code == 409
        save = await client.post(f"{path}/reports", json={})
        assert save.status_code == 201, save.text
        share = save.json()
        duplicate = await client.post(f"{path}/reports", json={})
        assert duplicate.json()["revision"] == share["revision"]
        assert share["source_content_omitted"] is True
        preview = await client.get(f"{path}/report.html", params={"revision": share["revision"]})
        redacted = await client.get(f"{path}/report.pdf", params={"revision": share["revision"]})
        assert preview.status_code == redacted.status_code == 200
        assert "frame-ancestors 'self'" in preview.headers["content-security-policy"]
        assert redacted.headers["content-type"] == "application/pdf"
        assert redacted.headers["cache-control"] == "no-store"
        with pymupdf.open(stream=redacted.content, filetype="pdf") as pdf:
            text = normalize("NFKC", "".join(page.get_text() for page in pdf))
            assert not [link for page in pdf for link in page.get_links()]
        for formatted in (preview.text, text):
            assert "Private source names" in formatted
            assert "Confidential" not in formatted
            assert private_text not in formatted
            assert "March 2025" not in formatted
        async with get_sessionmaker()() as db:
            snapshot = await db.scalar(
                select(ReportRevision.snapshot).where(ReportRevision.id == UUID(share["revision"]))
            )
        assert "Confidential" not in str(snapshot)

        approved = await client.post(
            f"{path}/reports", json={"include_source_content": True, "include_notes": True}
        )
        assert approved.status_code == 201, approved.text
        revision = approved.json()["revision"]
        assert revision != share["revision"]
        full_preview = await client.get(f"{path}/report.html", params={"revision": revision})
        full_pdf = await client.get(f"{path}/report.pdf", params={"revision": revision})
        assert full_preview.status_code == full_pdf.status_code == 200
        assert unsafe_markup not in full_preview.text
        assert "&lt;img" in full_preview.text
        assert "Confidential analyst note" in full_preview.text
        assert "Confidential action owner" in full_preview.text
        assert "Action closed" in full_preview.text
        assert "test-backup-ok" in full_preview.text
        assert "HTTP 429" in full_preview.text
        assert exception_text in full_preview.text
        assert "Synthetic primary policy · Version 1.1" in full_preview.text
        assert "Confidential policy title · Version 1.0" in full_preview.text
        with pymupdf.open(stream=full_pdf.content, filetype="pdf") as pdf:
            assert pdf.page_count > 1
            assert str(run_id) in pdf[0].get_text()
            pages = []
            for number, page in enumerate(pdf, start=1):
                assert page.rect == pymupdf.paper_rect("a4")
                pages.append(page.get_text())
                assert f"{number}/{pdf.page_count}" in pages[-1]
                assert all(
                    x0 >= 40 and x1 <= page.rect.width - 40
                    for x0, _, x1, *_ in page.get_text("words")
                )
            content = normalize("NFKC", "".join(pages))
            links = {link["uri"] for page in pdf for link in page.get_links()}
            assert any(f"/circulars/{detail['circular_id']}?evidence=0:" in uri for uri in links)
            assert any(f"#clause-{support['clause_id']}" in uri for uri in links)
        assert "Confidential analyst note" in content
        assert "Supporting policy clause E.2" in content
        assert "Circular obligation #" in full_preview.text
        assert "Circular obligation #" in content
        assert "Circular obligation #" not in preview.text
        assert "café ₹" in content
        assert "31 March 2025" in content and "2025-03-23" in content
        assert "page 2" in content and "END_LONG_TOKEN" in content
        update = await client.post(
            decision_path,
            json={"decision": "REJECTED", "revision": 2, "notes": "Updated note"},
        )
        assert update.status_code == 200, update.text
        assert update.json()["action_closed"] is False
        history_path = f"/api/assessments/findings/{finding_id}/review-history"
        history = await client.get(history_path, params={"limit": 1})
        assert history.status_code == 200 and history.headers["cache-control"] == "no-store"
        assert history.json()["total"] == 2
        previous = history.json()["items"][0]
        assert previous["revision"] == 2 and previous["decision"] == "ACCEPTED"
        assert previous["action_assignee"] == "Confidential action owner"
        assert previous["action_closed"] is True
        assert previous["notes"] == "Confidential analyst note"
        assert (await client.get(history_path, params={"offset": 2})).json()["items"] == []
        saved_again = await client.get(f"{path}/report.pdf", params={"revision": revision})
        assert saved_again.content == full_pdf.content
        listed = (await client.get(f"{path}/reports")).json()
        assert listed and all(item["decisions_current"] is False for item in listed)
        latest = (await client.post(f"{path}/reports", json={})).json()
        assert latest["decisions_current"] is True
        listed = (await client.get(f"{path}/reports")).json()
        assert [item["revision"] for item in listed if item["decisions_current"]] == [
            latest["revision"]
        ]
