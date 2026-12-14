"""Allow the measured Hub repository and revision for each model role.

Sentence Transformers 5.6.0 fixes CVE-2026-68770. Keep the local path
shadowing guard to enforce provenance. Only safetensors from the official
Hub or the owner's local cache are used. The named demo loads models offline.
The Hugging Face cache remains a trust boundary.
"""

from __future__ import annotations

import os
from typing import Literal

Role = Literal["embedding", "reranker"]

APPROVED: dict[Role, tuple[str, str]] = {
    "embedding": ("BAAI/bge-small-en-v1.5", "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"),
    "reranker": ("BAAI/bge-reranker-base", "2cfc18c9415c912f9d8155881c133215df768a70"),
}


class ModelSourceError(RuntimeError):
    """The configured model is not the approved Hub repository at its commit."""


def unapproved(role: Role, model: str, revision: str) -> str | None:
    """Why ``model`` at ``revision`` may not be the ``role`` model, or None."""
    approved_model, approved_revision = APPROVED[role]
    if model != approved_model:
        return (
            f"{model!r} is not the approved {role} model: only the Hugging Face repository "
            f"{approved_model} is loaded (no local paths, URLs or other repositories)"
        )
    if revision != approved_revision:
        return f"{model} is approved only at commit {approved_revision}, not {revision!r}"
    return None


def checked_source(role: Role, model: str, revision: str) -> str:
    """The Hub id to load now, or ModelSourceError if anything would replace it."""
    if reason := unapproved(role, model, revision):
        raise ModelSourceError(reason)
    from huggingface_hub import constants

    if constants.ENDPOINT != "https://huggingface.co":
        raise ModelSourceError("RegDelta models require the official Hugging Face Hub endpoint")
    # The loaders' own test (os.path.exists, relative to the working
    # directory); lexists also catches a link whose target is missing.
    if os.path.lexists(model):
        raise ModelSourceError(
            f"{os.path.abspath(model)} exists and would be loaded instead of the Hub "
            f"repository {model}; remove it or run from another directory"
        )
    return model
