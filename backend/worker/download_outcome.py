"""How a download run ends, decided without I/O.

``Outcome`` is what ``worker.download._end_job`` writes; the functions here only
build it. Stop intent and cancel flags are read by the orchestration, at the
points where they can change, before a verdict is asked for.
"""

from dataclasses import dataclass
from typing import Literal


def _postprocess_failure_status(downloaded: int) -> str:
    """Never report a post-processing failure as a completed download."""
    return "partial" if downloaded > 0 else "failed"


def _run_fetched_count(result) -> int:
    """Pages whose bytes this run actually obtained.

    `result.downloaded` counts what the gallery holds once the run ends. Under
    incremental repair that includes pages skipped without a fetch, so a run
    stopped at the 509 wall before obtaining anything still reports a large
    `downloaded`. Demoting a failure to a partial success on that basis records
    a run that accomplished nothing as one that gained content. Only plugins
    that draw the distinction set `fetched`; the rest fall back unchanged.
    """
    fetched = getattr(result, "fetched", None)
    if type(fetched) is not int:
        return getattr(result, "downloaded", 0)
    return fetched


def _import_outcome(importer) -> tuple[tuple[dict[str, str], ...], int]:
    """Read the public progressive-import outcome without trusting loose mocks."""
    failures = getattr(importer, "import_failures", ())
    success_count = getattr(importer, "import_success_count", 0)
    if not isinstance(failures, tuple):
        failures = ()
    if type(success_count) is not int:
        success_count = 0
    return failures, success_count


@dataclass(frozen=True)
class Outcome:
    """The terminal write of a run and the SAQ result that goes with it.

    ``release`` names what happens to the importer before the job is written;
    ``subscription`` is False for the gates that fail a job before it ran.
    """

    status: str
    response: dict
    error: str | None = None
    advance_success: bool | None = None
    release: Literal["abort", "cleanup"] | None = None
    subscription: bool = True


def cancelled_outcome() -> Outcome:
    return Outcome("cancelled", {"status": "cancelled"}, release="cleanup")


def failed_outcome(err: str, *, release: Literal["abort"] | None = "abort", subscription: bool = True) -> Outcome:
    return Outcome("failed", {"status": "failed", "error": err}, error=err, release=release, subscription=subscription)


def postprocess_failure_outcome(result, exc: Exception) -> Outcome:
    status = _postprocess_failure_status(_run_fetched_count(result))
    return Outcome(
        status,
        {"status": status, "downloaded": result.downloaded, "error": str(exc)},
        error=f"Post-download error: {exc}",
    )


def decide_verdict(
    result,
    *,
    all_failed: list[int],
    skipped_total: int,
    import_status: str | None,
    import_failures: tuple[dict[str, str], ...],
    import_success_count: int,
) -> Outcome:
    """Verdict on a run that was neither stopped, cancelled nor aborted."""
    # HR-002: if every file the importer attempted in this run failed and
    # none succeeded, the run is a genuine failure — not "done" and not
    # merely "partial" — regardless of what gallery-dl itself reported.
    if import_status == "failed":
        err = "All downloaded files failed to import"
        if import_failures:
            first = import_failures[0]
            err = f"{err}: {first['filename']} ({first['error_type']}: {first['error']})"
        return Outcome("failed", {"status": "failed", "error": err, "import_failures": len(import_failures)}, error=err)

    is_partial = bool(all_failed) or result.status in ("failed", "partial") or bool(import_failures)
    if is_partial:
        if import_failures and not all_failed and result.status not in ("failed", "partial"):
            partial_msg = (
                f"Partial — {len(import_failures)} file(s) failed to import ({import_success_count} succeeded)"
            )
        elif all_failed:
            partial_msg = f"Partial — {len(all_failed)} pages failed"
            if result.error:
                partial_msg = f"{partial_msg}; {result.error}"
        else:
            partial_msg = result.error or "Partial download"
        return Outcome(
            "partial",
            {"status": "partial", "downloaded": result.downloaded, "failed_pages": all_failed, "error": result.error},
            error=partial_msg,
        )

    zero_run = result.downloaded == 0 and skipped_total == 0
    return Outcome("done", {"status": "done", "downloaded": result.downloaded}, advance_success=not zero_run)
