"""Extract embedded text in a bounded subprocess without credentials or rendering."""

from __future__ import annotations

import json
import re
import sys

MAX_BYTES = 10 * 1024 * 1024
MAX_PAGES = 80
MAX_CHARS = 350_000
_ACTIVE_NAMES = re.compile(
    r"/(?:JavaScript|JS|EmbeddedFile|EmbeddedFiles|Launch|FileAttachment|"
    r"RichMedia|XFA|AA|OpenAction|GoToR|GoToE|SubmitForm|ImportData|Sound|Movie)\b"
)


class PDFRejected(Exception):
    """A safe, actionable message for a rejected upload."""


def main() -> None:
    import resource

    memory = 512 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (8, 9))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    import pymupdf

    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    payload = sys.stdin.buffer.read(MAX_BYTES + 1)
    try:
        with pymupdf.open(stream=payload, filetype="pdf") as pdf:
            if pdf.needs_pass or pdf.is_encrypted or "/Encrypt" in pdf.pdf_trailer():
                raise PDFRejected("Encrypted PDFs require an unlocked local copy.")
            if pdf.is_repaired or not pdf.page_count:
                raise PDFRejected("This PDF is damaged or has no pages.")
            if pdf.page_count > MAX_PAGES or pdf.xref_length() > 12_000:
                raise PDFRejected("This PDF exceeds the page or document complexity limit.")
            for index in range(1, pdf.xref_length()):
                obj = pdf.xref_object(index, compressed=True)
                names = re.sub(r"#([\da-fA-F]{2})", lambda m: chr(int(m[1], 16)), obj)
                if _ACTIVE_NAMES.search(names):
                    raise PDFRejected(
                        "Remove the PDF's attachments and active actions before upload."
                    )

            pages = []
            total = 0
            for page in pdf:
                page_text = page.get_text("text", sort=True)
                total += len(page_text)
                if total > MAX_CHARS or "\x00" in page_text:
                    raise PDFRejected(
                        "This PDF exceeds the text limit or has an unreadable text layer."
                    )
                pages.append(
                    {
                        "page_number": page.number + 1,
                        "text": page_text,
                        "sparse_image_page": len(page_text.strip()) < 20
                        and bool(page.get_images()),
                    }
                )
        result = {"pages": pages, "parser_version": f"PyMuPDF {pymupdf.VersionBind} text-v1"}
    except PDFRejected as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "Unreadable PDF."}
    sys.stdout.write(json.dumps(result))


if __name__ == "__main__":
    main()
