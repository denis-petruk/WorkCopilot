"""Manual, explicitly scoped résumé extraction using the production decoder."""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from job_automation.candidate.extraction import map_extracted_resume
from job_automation.candidate.privacy import extract_and_scrub_local_pii
from job_automation.config import AppSettings
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser
from job_automation.shared.errors import DomainError


async def _extract(path: Path) -> None:
    settings = AppSettings()
    decoder = LocalDocumentDecoder(max_bytes=settings.max_resume_bytes, max_pages=settings.max_resume_pages)
    with path.open("rb") as handle:
        decoded = decoder.decode(handle.read(settings.max_resume_bytes + 1), filename=path.name)
    parser = LLMResumeParser(
        OllamaLLMAdapter(settings, "MODEL_EXTRACT"),
        max_chars=settings.max_extract_chars,
        max_tokens=settings.ollama_num_predict,
        context_limit=settings.llm_num_ctx,
        timeout_s=settings.llm_timeout_s,
        max_retries=settings.max_extract_retries,
    )
    local = extract_and_scrub_local_pii(decoded.text)
    payload = await parser.extract(local.llm_safe_text)
    print(map_extracted_resume(payload, local).model_dump_json(indent=2))


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid extraction arguments. Supply one résumé path.\n")


def main(argv: Sequence[str] | None = None) -> None:
    cli = _ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("resume_file", type=Path)
    args = cli.parse_args(argv)
    try:
        asyncio.run(_extract(args.resume_file))
    except (OSError, DomainError, ValueError):
        cli.exit(1, "Résumé extraction failed. Check the file, configured model, and extraction limits.\n")


if __name__ == "__main__":
    main()
