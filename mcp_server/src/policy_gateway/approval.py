"""Ask a person to approve a call, and treat anything but a clear yes as no."""

import json
import os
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


BELL = "\a"  # rings the terminal so a waiting prompt is noticed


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


def discard_pending_input(fd: int | None = None) -> None:
    """Throw away everything typed so far, so that it cannot answer the next prompt.

    Reads go straight to the file descriptor, never through Python's buffered
    stdin, so nothing typed earlier can be waiting in a buffer this cannot see.
    """
    fd = sys.stdin.fileno() if fd is None else fd
    if os.isatty(fd):
        import termios

        # also drops a line that was typed but not yet finished with Enter
        termios.tcflush(fd, termios.TCIFLUSH)
    while select.select([fd], [], [], 0)[0]:
        if not os.read(fd, 4096):  # end of input
            break


def read_line_from_stdin(timeout: float, fd: int | None = None) -> str | None:
    """The next line typed, or None if the time runs out."""
    fd = sys.stdin.fileno() if fd is None else fd
    ready, _, _ = select.select([fd], [], [], timeout)
    if not ready:
        return None
    data = os.read(fd, 4096).decode("utf-8", errors="replace")
    return data.splitlines()[0] if data.strip() else ""


class TerminalApprover:
    """Prints the call and waits for "yes" on the terminal the gateway runs in."""

    def __init__(
        self,
        timeout: float,
        *,
        read_line: Callable[[float], str | None] = read_line_from_stdin,
        discard_input: Callable[[], None] = discard_pending_input,
        output: TextIO | None = None,
    ) -> None:
        self.timeout = timeout
        self._read_line = read_line
        self._discard_input = discard_input
        self._output = output
        self._lock = anyio.Lock()  # one prompt on screen at a time

    async def request(self, request: ApprovalRequest) -> ApprovalOutcome:
        async with self._lock:
            return await anyio.to_thread.run_sync(self._prompt, request, abandon_on_cancel=True)

    def _prompt(self, request: ApprovalRequest) -> ApprovalOutcome:
        output = self._output or sys.stderr
        # Before the prompt is shown: an answer only counts if it was typed
        # while this call was on screen.
        self._discard_input()
        output.write(BELL + format_request(request))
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
