"""Ask a person to approve a call, and treat anything but a clear yes as no."""

import json
import select
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, TextIO

import anyio
import anyio.to_thread


@dataclass(frozen=True)
class ApprovalRequest:
    tool: str
    arguments: Any  # already redacted
    rule: str | None
    reason: str
    run_id: str | None = None
    method: str | None = None
    path: str | None = None


@dataclass(frozen=True)
class ApprovalOutcome:
    approved: bool
    detail: str  # "approved", "denied", "timeout" or "approver error: ..."


class Approver(Protocol):
    async def request(self, request: ApprovalRequest) -> ApprovalOutcome: ...


async def ask(approver: Approver, request: ApprovalRequest, timeout: float) -> ApprovalOutcome:
    """Run an approver under a deadline. A timeout, an error or an odd answer is a denial."""
    try:
        with anyio.fail_after(timeout):
            outcome = await approver.request(request)
    except TimeoutError:
        return ApprovalOutcome(False, "timeout")
    except Exception as error:  # noqa: BLE001 - whatever went wrong, the answer is no
        return ApprovalOutcome(False, f"approver error: {type(error).__name__}")
    if isinstance(outcome, ApprovalOutcome) and outcome.approved is True:
        return outcome
    detail = outcome.detail if isinstance(outcome, ApprovalOutcome) else "denied"
    return ApprovalOutcome(False, detail)


def format_request(request: ApprovalRequest) -> str:
    lines = ["", "=" * 60, "APPROVAL NEEDED", f"  tool:   {request.tool}"]
    if request.method:
        lines.append(f"  call:   {request.method} {request.path}")
    lines.append(f"  rule:   {request.rule}")
    if request.run_id:
        lines.append(f"  run id: {request.run_id}")
    lines.append("  arguments:")
    body = json.dumps(request.arguments, indent=2, sort_keys=True, default=str)
    lines.extend("    " + line for line in body.splitlines())
    lines.append("=" * 60)
    return "\n".join(lines) + "\n"


def read_line_from_stdin(timeout: float) -> str | None:
    """One line typed after this call started, or None if the time runs out.

    Anything typed before the prompt appeared is thrown away first, so a stray
    "yes" from a moment ago cannot approve the call now on screen.
    """
    stream = sys.stdin
    if stream.isatty():
        import termios

        termios.tcflush(stream, termios.TCIFLUSH)
    ready, _, _ = select.select([stream], [], [], timeout)
    return stream.readline() if ready else None


class TerminalApprover:
    """Prints the call and waits for "yes" on the terminal the gateway runs in."""

    def __init__(
        self,
        timeout: float,
        *,
        read_line: Callable[[float], str | None] = read_line_from_stdin,
        output: TextIO | None = None,
    ) -> None:
        self.timeout = timeout
        self._read_line = read_line
        self._output = output
        self._lock = anyio.Lock()  # one prompt on screen at a time

    async def request(self, request: ApprovalRequest) -> ApprovalOutcome:
        async with self._lock:
            return await anyio.to_thread.run_sync(self._prompt, request, abandon_on_cancel=True)

    def _prompt(self, request: ApprovalRequest) -> ApprovalOutcome:
        output = self._output or sys.stderr
        output.write(format_request(request))
        output.write(f"Type 'yes' to approve (anything else denies, {self.timeout:.0f}s): ")
        output.flush()
        line = self._read_line(self.timeout)
        if line is None:
            output.write("\nNo answer in time: denied.\n")
            output.flush()
            return ApprovalOutcome(False, "timeout")
        approved = line.strip().lower() in ("y", "yes")
        output.write("Approved.\n" if approved else "Denied.\n")
        output.flush()
        return ApprovalOutcome(approved, "approved" if approved else "denied")
