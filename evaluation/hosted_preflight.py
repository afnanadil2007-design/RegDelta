"""Show the sanitized provider status or run one explicitly requested fictional probe."""

from __future__ import annotations

import argparse
import json
from typing import Literal

from pydantic import BaseModel

from app.ai.gateway import LLMGateway
from app.ai.hosted_dispatch import AnalysisRequest, EvidenceSlice
from app.core.config import get_settings


class ProbeAnswer(BaseModel):
    cadence: Literal["daily", "monthly", "annual"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", choices=("groq", "cloudflare"))
    parser.add_argument("--run-id", help="New operator-chosen ID for an approved probe")
    args = parser.parse_args()
    if bool(args.probe) != bool(args.run_id):
        parser.error("--probe and --run-id are required together to dispatch")
    settings = get_settings()
    gateway = LLMGateway(settings)
    if not args.probe:
        print(json.dumps(gateway.hosted_status(settings.postgres_db), indent=2))
        return 0

    request = AnalysisRequest(
        task="probe",
        schema_version="synthetic-cadence-probe-v1",
        scope=settings.postgres_db,
        request_id=args.run_id,
        instructions="Extract the required review cadence from the fictional source.",
        evidence=(
            EvidenceSlice(
                "rd-probe:v1:1",
                "synthetic",
                "Fictional circular RD-Probe requires a monthly review.",
            ),
        ),
        output=ProbeAnswer,
        max_output_tokens=384,
        preferred_provider=args.probe,
    )
    result = gateway.complete_hosted(request)
    correct = result.output is not None and result.output.cadence == "monthly"
    print(
        json.dumps(
            {
                "passed": correct,
                "failure": result.failure or (None if correct else "unexpected_probe_answer"),
                "receipts": [receipt.model_dump(mode="json") for receipt in result.receipts],
            },
            indent=2,
        )
    )
    return 0 if correct else 1


if __name__ == "__main__":
    raise SystemExit(main())
