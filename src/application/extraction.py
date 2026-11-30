"""Use cases for extracting Candidate and Job domain models with fingerprinted caching."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from application.ports import CacheStore, LLMClient, ParsedJob, ResumeParser
from application.prompts import JOB_EXTRACTION_PROMPT
from domain.candidate import Candidate, CandidateInterestInference
from domain.job import Job
from domain.text import MAX_JOB_CHARS, extract_job_url

_INTEREST_INFERENCE_PREFIX = (
    "KEYWORDS: candidate interests, domain focus, industries, hobbies\n"
    "Infer up to 24 concise candidate domain interests from the résumé text below. "
    "Do not invent skills, credentials, or work history.\n"
)


def _cache_fingerprint(
    content_sha256: str,
    schema: type[BaseModel],
    prompt_prefix: str,
    model_name: str,
) -> str:
    """Combine content hash with schema, prompt, and model fingerprint to prevent stale cache hits."""
    payload = json.dumps(
        {
            "content": content_sha256,
            "schema": schema.model_json_schema(),
            "prompt": prompt_prefix,
            "model": model_name,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def parse_job_record(raw_job: dict[str, Any]) -> ParsedJob:
    """Build clean posting text, SHA-256 hash, and URL from a raw scraped job dict."""
    if not isinstance(raw_job, dict):
        raise TypeError("Expected a job dictionary")

    job_url = extract_job_url(raw_job)

    salary_parts = [
        str(raw_job["min_amount"]) if raw_job.get("min_amount") is not None else "",
        str(raw_job["max_amount"]) if raw_job.get("max_amount") is not None else "",
    ]
    salary_range = "-".join(p for p in salary_parts if p)
    salary_line = " ".join(
        part
        for part in (salary_range, str(raw_job.get("currency") or ""), str(raw_job.get("interval") or ""))
        if part
    ).strip()

    lines = [
        f"Title: {raw_job['title']}" if raw_job.get("title") else "",
        f"Company: {raw_job['company']}" if raw_job.get("company") else "",
        f"Location: {raw_job['location']}" if raw_job.get("location") else "",
        f"Employment type: {raw_job['job_type']}" if raw_job.get("job_type") else "",
        f"Job level: {raw_job['job_level']}" if raw_job.get("job_level") else "",
        f"Remote: {raw_job['is_remote']}" if raw_job.get("is_remote") is not None else "",
        f"Work mode: {raw_job['work_from_home_type']}" if raw_job.get("work_from_home_type") else "",
        f"Compensation: {salary_line}" if salary_line else "",
        f"Company overview: {raw_job['company_description']}" if raw_job.get("company_description") else "",
        str(raw_job.get("description") or "").strip(),
    ]
    text = "\n".join(line for line in lines if line).strip()

    if not text:
        raise ValueError("Job record contains no extractable text")
    if len(text) > MAX_JOB_CHARS:
        text = text[:MAX_JOB_CHARS]

    return ParsedJob(
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        text=text,
        job_url=str(job_url).strip() if job_url else None,
    )


async def extract_candidate(
    path: Path | str,
    *,
    parser: ResumeParser,
    llm: LLMClient,
    cache: CacheStore | None = None,
) -> Candidate:
    """Decode a résumé deterministically via `Candidate.from_parsed_resume` and infer cached interests."""
    parsed = parser.parse(path)
    candidate = Candidate.from_parsed_resume(parsed=parsed)

    cache_key = _cache_fingerprint(
        parsed.sha256,
        CandidateInterestInference,
        _INTEREST_INFERENCE_PREFIX,
        llm.model_name("MODEL_EXTRACT"),
    )
    inference: CandidateInterestInference | None = None
    if cache is not None:
        inference = cache.load("candidate_interests", cache_key, CandidateInterestInference)

    if inference is None:
        prompt = f"{_INTEREST_INFERENCE_PREFIX}\n<resume_text>\n{parsed.text}\n</resume_text>"
        raw_result = await llm.invoke(
            prompt,
            CandidateInterestInference,
            model_env="MODEL_EXTRACT",
            num_predict=256,
        )
        if isinstance(raw_result, Candidate):
            return raw_result.rollup_skills()
        inference = raw_result
        if cache is not None:
            cache.save("candidate_interests", cache_key, inference)

    merged_interests = list(dict.fromkeys([*candidate.interests, *inference.candidate_interests]))[:24]
    if merged_interests != candidate.interests:
        candidate = candidate.model_copy(update={"interests": merged_interests})
    return candidate


async def extract_job(
    raw_job: dict[str, Any],
    *,
    llm: LLMClient,
    cache: CacheStore | None = None,
) -> Job:
    """Extract a validated Job from a raw job posting dict."""
    parsed = parse_job_record(raw_job)
    cache_key = _cache_fingerprint(
        parsed.sha256,
        Job,
        JOB_EXTRACTION_PROMPT.prefix,
        llm.model_name("MODEL_EXTRACT"),
    )
    if cache is not None:
        cached = cache.load("jobs", cache_key, Job)
        if cached is not None:
            return cached

    prompt = JOB_EXTRACTION_PROMPT.format(
        current_date=date.today().isoformat(),
        job_url=parsed.job_url or "",
        job_text=parsed.text,
    )
    job = await llm.invoke(prompt, Job, model_env="MODEL_EXTRACT", num_predict=4096)
    if parsed.job_url and not job.job_url:
        job = job.model_copy(update={"job_url": parsed.job_url})

    if cache is not None:
        cache.save("jobs", cache_key, job)
    return job
