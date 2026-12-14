"""Regenerate the fictional PDFs used by the README walkthrough.

Usage: python scripts/make_demo_documents.py [output-directory]

Every document is invented. None is a real regulation or a real company policy.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

BANNER = "SYNTHETIC TEST DOCUMENT | NOT A REAL REGULATION"
FOOTER = "Fictional training material. No legal or operational authority."

DOCUMENTS = {
    "harborlight_circular.pdf": {
        "issuer": "Fictional Harborlight Facilities Standards Board",
        "title": "Facility safety and records circular",
        "fields": [
            ("Circular number", "HFSB-FICTIONAL/2026/12"),
            ("Issued", "2026-11-20"),
            ("Effective", "2026-12-01"),
        ],
        "preamble": (
            "This fictional circular applies to operators of occupied commercial buildings "
            "from its effective date."
        ),
        "clauses": [
            (
                "Routine inspections",
                "Building operators must inspect emergency lighting at least once every 30 days.",
            ),
            (
                "Incident notification",
                "Building operators must report actual emergency evacuation incidents to the "
                "safety board within 12 hours of detection. Scheduled evacuation drills are "
                "exempt from this reporting requirement.",
            ),
            (
                "Record retention",
                "Building operators must retain emergency lighting inspection records for at "
                "least 5 years.",
            ),
            (
                "Corrective action",
                "Building operators must submit a corrective action plan within 7 calendar days "
                "after receiving a written safety deficiency notice.",
            ),
        ],
    },
    "harborlight_policy.pdf": {
        "issuer": "Fictional Harborlight Property Services",
        "title": "Building safety operations manual",
        "fields": [
            ("Reference", "HPS-SAFETY-001"),
            ("Version", "1"),
            ("Effective", "2026-09-01"),
        ],
        "preamble": (
            "This fictional manual applies to all occupied commercial buildings managed by "
            "Harborlight Property Services."
        ),
        "clauses": [
            (
                "Routine inspections",
                "Building operators must inspect emergency lighting at least once every 14 days.",
            ),
            (
                "Incident notification",
                "Building operators must report actual emergency evacuation incidents to the "
                "safety board within 24 hours of detection. Scheduled evacuation drills are "
                "exempt from this reporting requirement.",
            ),
            (
                "Corrective action",
                "Building operators must submit a corrective action plan within 7 calendar days "
                "after receiving a written safety deficiency notice.",
            ),
        ],
    },
}


def render(document: dict) -> bytes:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=595, height=842)
        y = 60.0

        def line(text: str, x: float = 56, size: float = 10, font: str = "helv") -> None:
            nonlocal y
            page.insert_text((x, y), text, fontsize=size, fontname=font)
            y += size * 1.6

        def paragraph(text: str) -> None:
            nonlocal y
            box = pymupdf.Rect(56, y - 9, 539, y + 80)
            spare = page.insert_textbox(box, text, fontsize=10, fontname="helv", lineheight=1.5)
            if spare < 0:
                raise ValueError("A demo paragraph does not fit its box.")
            y += 80 - spare + 14

        line(BANNER, size=8, font="hebo")
        y += 10
        line(document["issuer"], size=10)
        line(document["title"], size=16, font="hebo")
        y += 16
        for label, value in document["fields"]:
            page.insert_text((56, y), label, fontsize=10, fontname="hebo")
            page.insert_text((190, y), value, fontsize=10, fontname="helv")
            y += 17
        y += 24
        paragraph(document["preamble"])
        for number, (heading, body) in enumerate(document["clauses"], start=1):
            y += 6
            line(f"{number}. {heading}", size=11, font="hebo")
            paragraph(body)
        page.insert_text((56, 800), FOOTER, fontsize=8, fontname="helv")
        pdf.set_metadata({"title": document["title"], "author": document["issuer"]})
        return pdf.tobytes(deflate=True, no_new_id=True)


def main() -> None:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parents[1] / "data/demo"
    target.mkdir(parents=True, exist_ok=True)
    for name, document in DOCUMENTS.items():
        (target / name).write_bytes(render(document))
        print(target / name)


if __name__ == "__main__":
    main()
