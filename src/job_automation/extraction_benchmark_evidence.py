"""Read-only Git provenance, security guards, opt-in Result Cache, and atomic JSON evidence writer."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from job_automation.extraction_benchmark import (
    ArmSettingsSnapshot,
    CaseArmMeasurement,
    PhaseAggregateStats,
)
from job_automation.extraction_benchmark_facts import BenchmarkCaseRecord
from job_automation.shared.errors import DomainError

RESULT_SCHEMA_VERSION: Literal[1] = 1
HumanRatingChoice = Literal["A better", "B better", "tie", "both unacceptable"]

_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_CACHE_KEY_RE = re.compile(r"^[0-9a-f]{64}$")
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class BenchmarkSecurityError(DomainError):
    """Raised when an endpoint host or persistence destination violates security boundaries."""


class BenchmarkProvenanceError(DomainError):
    """Raised when read-only Git provenance cannot be captured or drifts mid-run."""


class BenchmarkPersistenceError(DomainError):
    """Raised when atomic outside-Git JSON persistence fails."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class CheckoutProvenance(_StrictModel):
    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    is_dirty: bool


class BlindCaseAssignment(_StrictModel):
    case_id: str = Field(min_length=1)
    case_revision: int = Field(gt=0)
    case_kind: Literal["resume", "job_requirements"]
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    label_a_arm: Literal["arm_1", "arm_2"]
    label_b_arm: Literal["arm_1", "arm_2"]
    execution_order: tuple[Literal["arm_1", "arm_2"], Literal["arm_1", "arm_2"]]
    human_rating: HumanRatingChoice

    @model_validator(mode="after")
    def _validate_distinct_labels(self) -> Self:
        if self.label_a_arm == self.label_b_arm:
            raise ValueError("label_arms_must_differ")
        if set(self.execution_order) != {"arm_1", "arm_2"}:
            raise ValueError("execution_order_must_cover_both_arms")
        return self


class ComparisonResultRecord(_StrictModel):
    result_schema_version: Literal[1] = RESULT_SCHEMA_VERSION
    run_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,64}$")
    created_at_utc: datetime
    dataset_id: str = Field(min_length=1)
    dataset_split: Literal["held_out"] = "held_out"
    dataset_revision: str = Field(min_length=1)
    dataset_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    application_commit_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    application_is_dirty: bool
    workflow_id: str = Field(min_length=1)
    resume_validator_id: str = Field(min_length=1)
    job_validator_id: str = Field(min_length=1)
    scorer_version: str = Field(min_length=1)
    arms: dict[Literal["arm_1", "arm_2"], ArmSettingsSnapshot]
    case_assignments: tuple[BlindCaseAssignment, ...]
    measurements: tuple[CaseArmMeasurement, ...]
    aggregates: dict[
        Literal["arm_1", "arm_2"],
        dict[Literal["first_response", "final_result"], PhaseAggregateStats],
    ]

    @model_validator(mode="after")
    def _validate_utc_and_arms(self) -> Self:
        if self.created_at_utc.utcoffset() != timedelta(0):
            raise ValueError("created_at_utc_must_be_utc")
        if set(self.arms.keys()) != {"arm_1", "arm_2"}:
            raise ValueError("arms_must_contain_arm_1_and_arm_2")
        if set(self.aggregates.keys()) != {"arm_1", "arm_2"}:
            raise ValueError("aggregates_must_contain_arm_1_and_arm_2")
        return self


def validate_loopback_ollama_host(ollama_host: str) -> str:
    """Validate that an Ollama endpoint is strictly loopback without credentials, query, or fragment."""
    cleaned = ollama_host.strip()
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError:
        raise BenchmarkSecurityError("benchmark:non_loopback_or_unsafe_host") from None
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
        or parsed.hostname not in _LOOPBACK_HOSTS
        or bool(parsed.query)
        or bool(parsed.fragment)
    ):
        raise BenchmarkSecurityError("benchmark:non_loopback_or_unsafe_host")
    return cleaned


def default_application_repo_root() -> Path:
    """Return the job_automation checkout root associated with this package."""
    return Path(__file__).resolve().parents[2]


def _run_git_readonly(args: list[str], cwd: Path) -> bytes:
    try:
        completed = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", *args],
            cwd=cwd,
            env={"PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise BenchmarkProvenanceError("benchmark:git_checkout_unavailable") from None
    if completed.returncode != 0:
        raise BenchmarkProvenanceError("benchmark:git_checkout_unavailable")
    return completed.stdout


def capture_checkout_provenance(repo_root: Path | None = None) -> CheckoutProvenance:
    """Capture commit SHA and dirty boolean via bounded read-only Git commands."""
    root = repo_root if repo_root is not None else default_application_repo_root()
    if not root.is_dir():
        raise BenchmarkProvenanceError("benchmark:git_checkout_unavailable")
    toplevel = _run_git_readonly(["rev-parse", "--show-toplevel"], root).strip()
    if not toplevel:
        raise BenchmarkProvenanceError("benchmark:git_checkout_unavailable")
    head_raw = _run_git_readonly(["rev-parse", "HEAD"], root).strip().decode("ascii", errors="strict")
    if _COMMIT_SHA_RE.fullmatch(head_raw) is None:
        raise BenchmarkProvenanceError("benchmark:git_checkout_unavailable")
    status_raw = _run_git_readonly(
        ["--no-optional-locks", "status", "--porcelain=v1", "-z", "--untracked-files=normal"],
        root,
    )
    return CheckoutProvenance(commit_sha=head_raw, is_dirty=bool(status_raw))


def verify_provenance_unchanged(
    initial: CheckoutProvenance,
    repo_root: Path | None = None,
) -> CheckoutProvenance:
    """Re-verify Git commit SHA and dirty state have not drifted mid-run."""
    current = capture_checkout_provenance(repo_root)
    if current.commit_sha != initial.commit_sha or current.is_dirty != initial.is_dirty:
        raise BenchmarkProvenanceError("benchmark:provenance_drifted")
    return current


def default_evidence_directory(app_data_root: Path) -> Path:
    return app_data_root / "benchmarks" / "extraction"


def default_result_cache_directory(app_data_root: Path) -> Path:
    return app_data_root / "benchmarks" / "extraction_cache"


def _check_outside_git(path: Path) -> None:
    env = {"PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"], cwd=path, env=env,
            capture_output=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise BenchmarkSecurityError("benchmark:git_probe_unavailable") from None
    if result.returncode == 0 and result.stdout.strip() == b"true":
        raise BenchmarkSecurityError("benchmark:in_git_destination_rejected")
    if result.returncode != 128 or b"not a git repository" not in result.stderr.lower():
        raise BenchmarkSecurityError("benchmark:git_probe_indeterminate")


@contextmanager
def _evidence_directory(target_dir: Path, *, create: bool = True) -> Iterator[tuple[Path, int, Callable[[], None]]]:
    """Open each directory without following symlinks and retain descriptors for all operations."""
    if ".." in target_dir.parts:
        raise BenchmarkSecurityError("benchmark:path_traversal_rejected")
    anchored = target_dir.expanduser().absolute()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        try:
            directory = os.open("/", flags)
            stack.callback(os.close, directory)
            edges: list[tuple[int, str, int]] = []
            root_info = os.fstat(directory)

            def check_chain() -> None:
                current_root = os.stat("/", follow_symlinks=False)
                if (current_root.st_dev, current_root.st_ino) != (root_info.st_dev, root_info.st_ino):
                    raise BenchmarkSecurityError("benchmark:directory_drift")
                try:
                    for parent, name, child_fd in edges:
                        named = os.stat(name, dir_fd=parent, follow_symlinks=False)
                        opened = os.fstat(child_fd)
                        if not stat.S_ISDIR(named.st_mode) or (named.st_dev, named.st_ino) != (
                            opened.st_dev, opened.st_ino
                        ):
                            raise BenchmarkSecurityError("benchmark:directory_drift")
                except OSError:
                    raise BenchmarkSecurityError("benchmark:directory_drift") from None

            def check_git_marker(fd: int) -> None:
                try:
                    os.stat(".git", dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    return
                raise BenchmarkSecurityError("benchmark:in_git_destination_rejected")

            check_git_marker(directory)
            parent_path = Path("/")
            for part in anchored.parts[1:]:
                parent_info = os.fstat(directory)
                if parent_info.st_uid not in {0, os.geteuid()}:
                    raise BenchmarkSecurityError("benchmark:unsafe_ancestor")
                sticky = bool(parent_info.st_mode & stat.S_ISVTX)
                if parent_info.st_mode & 0o022 and not sticky:
                    raise BenchmarkSecurityError("benchmark:unsafe_ancestor")
                try:
                    child = os.open(part, flags, dir_fd=directory)
                except FileNotFoundError:
                    if not create:
                        raise
                    check_chain()
                    _check_outside_git(parent_path)
                    check_chain()
                    os.mkdir(part, 0o700, dir_fd=directory)
                    child = os.open(part, flags, dir_fd=directory)
                stack.callback(os.close, child)
                if os.fstat(child).st_uid not in {0, os.geteuid()}:
                    raise BenchmarkSecurityError("benchmark:unsafe_ancestor")
                edges.append((directory, part, child))
                directory = child
                parent_path /= part
                check_git_marker(directory)
            info = os.fstat(directory)
            if info.st_uid != os.geteuid():
                raise BenchmarkSecurityError("benchmark:unowned_directory_rejected")
            if stat.S_IMODE(info.st_mode) != 0o700:
                raise BenchmarkSecurityError("benchmark:unsafe_directory_mode")
            check_chain()
            _check_outside_git(anchored)
            check_chain()
        except FileNotFoundError:
            raise
        except BenchmarkSecurityError:
            raise
        except OSError:
            raise BenchmarkSecurityError("benchmark:unsafe_directory") from None
        yield anchored, directory, check_chain


def validate_evidence_directory(target_dir: Path) -> Path:
    """Enforce outside-Git, non-symlink, traversal-free, owner-only 0700 directory guarantees."""
    with _evidence_directory(target_dir) as (anchored, _, _check):
        return anchored


def _atomic_write_private_json(destination_path: Path, payload_bytes: bytes, *, allow_overwrite: bool) -> Path:
    tmp_name = f".tmp_{secrets.token_hex(12)}.json"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with _evidence_directory(destination_path.parent) as (parent, directory, check_chain):
        published_identity: tuple[int, int] | None = None
        handle_opened = False
        try:
            check_chain()
            fd = os.open(tmp_name, flags, 0o600, dir_fd=directory)
        except OSError as exc:
            raise BenchmarkPersistenceError("benchmark:temp_file_open_failed") from exc
        try:
            with os.fdopen(fd, "wb") as handle:
                handle_opened = True
                tmp_info = os.fstat(handle.fileno())
                published_identity = (tmp_info.st_dev, tmp_info.st_ino)
                check_chain()
                named_tmp = os.stat(tmp_name, dir_fd=directory, follow_symlinks=False)
                if (named_tmp.st_dev, named_tmp.st_ino) != published_identity or not stat.S_ISREG(tmp_info.st_mode):
                    raise BenchmarkSecurityError("benchmark:unsafe_temp_file")
                os.fchmod(handle.fileno(), 0o600)
                tmp_info = os.fstat(handle.fileno())
                if tmp_info.st_uid != os.geteuid() or stat.S_IMODE(tmp_info.st_mode) != 0o600:
                    raise BenchmarkSecurityError("benchmark:unsafe_temp_file")
                check_chain()
                handle.write(payload_bytes)
                handle.flush()
                os.fsync(handle.fileno())
                tmp_info = os.fstat(handle.fileno())
                published_identity = (tmp_info.st_dev, tmp_info.st_ino)
                check_chain()
                named_tmp = os.stat(tmp_name, dir_fd=directory, follow_symlinks=False)
                if (named_tmp.st_dev, named_tmp.st_ino) != published_identity or not stat.S_ISREG(named_tmp.st_mode):
                    raise BenchmarkSecurityError("benchmark:unsafe_temp_file")
                if allow_overwrite:
                    os.replace(tmp_name, destination_path.name, src_dir_fd=directory, dst_dir_fd=directory)
                else:
                    try:
                        os.link(
                            tmp_name, destination_path.name, src_dir_fd=directory, dst_dir_fd=directory,
                            follow_symlinks=False,
                        )
                    except FileExistsError:
                        raise BenchmarkPersistenceError("benchmark:result_already_exists") from None
                    named_tmp = os.stat(tmp_name, dir_fd=directory, follow_symlinks=False)
                    if (named_tmp.st_dev, named_tmp.st_ino) != published_identity or not stat.S_ISREG(
                        named_tmp.st_mode
                    ):
                        raise BenchmarkSecurityError("benchmark:unsafe_temp_file")
                    os.unlink(tmp_name, dir_fd=directory)
                check_chain()
                named = os.stat(destination_path.name, dir_fd=directory, follow_symlinks=False)
                if (named.st_dev, named.st_ino) != published_identity or not stat.S_ISREG(named.st_mode):
                    raise BenchmarkSecurityError("benchmark:unsafe_result")
                return parent / destination_path.name
        except Exception as exc:
            if not handle_opened:
                try:
                    info = os.fstat(fd)
                    published_identity = (info.st_dev, info.st_ino)
                finally:
                    os.close(fd)
            if published_identity is not None:
                try:
                    named_tmp = os.stat(tmp_name, dir_fd=directory, follow_symlinks=False)
                    if (named_tmp.st_dev, named_tmp.st_ino) == published_identity:
                        os.unlink(tmp_name, dir_fd=directory)
                except OSError:
                    pass
                try:
                    named = os.stat(destination_path.name, dir_fd=directory, follow_symlinks=False)
                    if (named.st_dev, named.st_ino) == published_identity:
                        os.unlink(destination_path.name, dir_fd=directory)
                except OSError:
                    pass
            if isinstance(exc, (BenchmarkPersistenceError, BenchmarkSecurityError)):
                raise
            raise BenchmarkPersistenceError("benchmark:atomic_publish_failed") from exc


def compute_result_cache_key(
    case: BenchmarkCaseRecord,
    arm_settings: ArmSettingsSnapshot,
    *,
    application_commit_sha: str,
    prompt_version: str,
    wire_schema_sha256: str,
    validator_id: str,
) -> str:
    """Compute a deterministic SHA-256 key for the opt-in outside-Git Result Cache."""
    payload = {
        "case_id": case.case_id,
        "case_revision": case.case_revision,
        "case_kind": case.kind,
        "source_sha256": case.source_sha256,
        "application_commit_sha": application_commit_sha,
        "requested_model": arm_settings.requested_model,
        "ollama_reasoning": arm_settings.ollama_reasoning,
        "ollama_temperature": arm_settings.ollama_temperature,
        "llm_num_ctx": arm_settings.llm_num_ctx,
        "resume_max_tokens": arm_settings.resume_max_tokens,
        "job_max_tokens": arm_settings.job_max_tokens,
        "resume_max_chars": arm_settings.resume_max_chars,
        "resume_max_retries": arm_settings.resume_max_retries,
        "job_max_chars": arm_settings.job_max_chars,
        "seed": arm_settings.seed,
        "prompt_version": prompt_version,
        "wire_schema_sha256": wire_schema_sha256,
        "validator_id": validator_id,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def lookup_cached_arm_result(
    cache_dir: Path,
    cache_key: str,
    *,
    provenance: CheckoutProvenance,
) -> CaseArmMeasurement | None:
    """Look up a previously cached clean-checkout arm measurement, or return None."""
    if provenance.is_dirty or _CACHE_KEY_RE.fullmatch(cache_key) is None:
        return None
    try:
        with _evidence_directory(cache_dir, create=False) as (_, directory, check_chain):
            try:
                check_chain()
                fd = os.open(f"{cache_key}.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                with os.fdopen(fd, "r", encoding="utf-8") as handle:
                    info = os.fstat(handle.fileno())
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_uid != os.geteuid()
                        or stat.S_IMODE(info.st_mode) != 0o600
                    ):
                        return None
                    check_chain()
                    return CaseArmMeasurement.model_validate_json(handle.read())
            except (OSError, ValueError):
                return None
    except FileNotFoundError:
        return None


def store_cached_arm_result(
    cache_dir: Path,
    cache_key: str,
    measurement: CaseArmMeasurement,
    *,
    provenance: CheckoutProvenance,
) -> Path | None:
    """Store a clean-checkout, scored/empty arm measurement in the outside-Git Result Cache."""
    if provenance.is_dirty or _CACHE_KEY_RE.fullmatch(cache_key) is None:
        return None
    if measurement.final_result.status not in {"scored", "exact_empty_match"}:
        return None
    validated_dir = validate_evidence_directory(cache_dir)
    entry_path = validated_dir / f"{cache_key}.json"
    payload = (measurement.model_dump_json(indent=2) + "\n").encode("utf-8")
    return _atomic_write_private_json(entry_path, payload, allow_overwrite=True)


def publish_comparison_result(
    record: ComparisonResultRecord,
    destination_dir: Path,
) -> Path:
    """Atomically publish a ComparisonResultRecord outside Git at mode 0600 without overwriting."""
    validated_dir = validate_evidence_directory(destination_dir)
    target_path = validated_dir / f"{record.run_id}.json"
    if target_path.exists() or os.path.islink(target_path):
        raise BenchmarkPersistenceError("benchmark:result_already_exists")
    payload = (record.model_dump_json(indent=2) + "\n").encode("utf-8")
    return _atomic_write_private_json(target_path, payload, allow_overwrite=False)


__all__ = [
    "RESULT_SCHEMA_VERSION",
    "HumanRatingChoice",
    "BenchmarkSecurityError",
    "BenchmarkProvenanceError",
    "BenchmarkPersistenceError",
    "CheckoutProvenance",
    "BlindCaseAssignment",
    "ComparisonResultRecord",
    "validate_loopback_ollama_host",
    "default_application_repo_root",
    "capture_checkout_provenance",
    "verify_provenance_unchanged",
    "default_evidence_directory",
    "default_result_cache_directory",
    "validate_evidence_directory",
    "compute_result_cache_key",
    "lookup_cached_arm_result",
    "store_cached_arm_result",
    "publish_comparison_result",
]
