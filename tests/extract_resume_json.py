"""Zero-argument entry point for uncapped résumé extraction returning full Candidate JSON."""

from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path

from dotenv import load_dotenv

from job_automation.config import AppSettings
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RESUME_FILE = Path(
    "/Users/denispetruk/WorkCopilot/job_automation/docs/Petruk_Denis_Resume_original.pdf"
)



def _decode_resume_uncapped(path: Path) -> str:
    """Decode a local résumé file (.txt, .md, .pdf, .docx) with no size, page, or char caps."""
    data = path.read_bytes()
    if not data:
        raise ValueError(f"Resume file is empty: {path}")

    suffix = path.suffix.casefold()
    if suffix in {".txt", ".md"}:
        return data.decode("utf-8-sig")
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ValueError(f"Encrypted PDF is not supported: {path}")
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    if suffix == ".docx":
        from docx import Document

        doc = Document(io.BytesIO(data))
        return "\n".join(p.text for p in doc.paragraphs if p.text)
    raise ValueError(f"Unsupported résumé format '{suffix}': {path}")


def extract_resume_to_json(
    resume_file: str | Path = DEFAULT_RESUME_FILE,
    *,
    model_extract: str | None = None,
) -> str:
    """Run the full résumé extraction step without caps and return Candidate JSON."""
    load_dotenv(_PROJECT_ROOT / ".env", override=False)

    path = Path(resume_file).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Resume file not found: {path}")

    text = _decode_resume_uncapped(path)
    settings = AppSettings(model_extract=model_extract) if model_extract else AppSettings()
    if not settings.model_extract.strip():
        raise ValueError(
            "MODEL_EXTRACT is not configured. Set MODEL_EXTRACT (or JOB_AGENT_MODEL_EXTRACT) "
            "in job_automation/.env, export it in your shell, or pass model_extract='...'."
        )

    adapter = OllamaLLMAdapter(settings, "MODEL_EXTRACT")
    parser = LLMResumeParser(
        adapter,
        max_chars=sys.maxsize,
        max_tokens=1_000_000,
        timeout_s=86_400.0,
    )

    async def _run() -> str:
        candidate = await parser.parse(text, filename=path.name)
        return candidate.model_dump_json(indent=2)

    return asyncio.run(_run())


def main() -> None:
    print(extract_resume_to_json(DEFAULT_RESUME_FILE))


if __name__ == "__main__":
    main()
