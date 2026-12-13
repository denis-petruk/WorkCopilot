"""Manual, explicitly scoped résumé extraction using the production pipeline."""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from job_automation.candidate.domain.extraction import map_extracted_resume_indexed, validate_and_normalize_extraction
from job_automation.candidate.domain.privacy import extract_and_scrub_local_pii
from job_automation.entrypoints.bootstrap import build_extraction_pipeline
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.shared.errors import DomainError


async def _extract(path: Path) -> None:
    settings = AppSettings()
    decoder = LocalDocumentDecoder(max_bytes=settings.max_resume_bytes, max_pages=settings.max_resume_pages)
    with path.open("rb") as handle:
        decoded = decoder.decode(handle.read(settings.max_resume_bytes + 1), filename=path.name)
    parser = build_extraction_pipeline(settings)
    local = extract_and_scrub_local_pii(decoded.text)
    payload = await parser.extract(local.llm_safe_text)
    normalized = validate_and_normalize_extraction(payload, source_text=decoded.text)
    print(map_extracted_resume_indexed(normalized.payload, local)[0].model_dump_json(indent=2))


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
