import functools
import io
import os

import anyio
import pytest

from fakes import CrashingApprover, ScriptedApprover, SilentApprover
from policy_gateway.approval import (
    ApprovalOutcome,
    ApprovalRequest,
    TerminalApprover,
    ask,
    discard_pending_input,
    format_request,
    read_line_from_stdin,
)

pytestmark = pytest.mark.anyio

REQUEST = ApprovalRequest(
    tool="api_write",
    arguments={"operation": "PostProducts", "parameters": {"name": "Tea club"}},
    rule="create",
    reason="rule 'create'",
    run_id="run-7",
)


def terminal(answer: str | None, timeout: float = 30.0):
    output = io.StringIO()
    seen = []

    def read_line(limit: float) -> str | None:
        seen.append(limit)
        return answer

    approver = TerminalApprover(
        timeout, read_line=read_line, discard_input=lambda: None, output=output
    )
    return approver, output, seen


@pytest.mark.parametrize("answer", ["yes\n", "y\n", "YES\n", "  Yes  \n"])
async def test_a_clear_yes_approves(answer):
    approver, output, _ = terminal(answer)
    assert await approver.request(REQUEST) == ApprovalOutcome(True, "approved")
    assert "Approved." in output.getvalue()


@pytest.mark.parametrize("answer", ["no\n", "n\n", "\n", "", "yess\n", "y es\n", "ok\n", "sure\n"])
async def test_anything_else_denies(answer):
    approver, output, _ = terminal(answer)
    assert await approver.request(REQUEST) == ApprovalOutcome(False, "denied")
    assert "Denied." in output.getvalue()


async def test_no_answer_in_time_is_a_denial():
    approver, output, seen = terminal(None, timeout=45.0)
    assert await approver.request(REQUEST) == ApprovalOutcome(False, "timeout")
    assert seen == [45.0]
    assert "denied" in output.getvalue()


async def test_the_prompt_shows_what_is_being_approved():
    approver, output, _ = terminal("no\n")
    await approver.request(REQUEST)
    shown = output.getvalue()
    for expected in ("APPROVAL NEEDED", "api_write", "PostProducts", "Tea club", "create", "run-7"):
        assert expected in shown


def test_format_shows_method_and_path_when_there_is_one():
    request = ApprovalRequest("api", {}, "http-create", "r", method="POST", path="/v1/products")
    assert "POST /v1/products" in format_request(request)


async def test_ask_passes_an_approval_through():
    approver = ScriptedApprover(True)
    assert await ask(approver, REQUEST, 1.0) == ApprovalOutcome(True, "approved")
    assert approver.requests == [REQUEST]


async def test_ask_turns_silence_into_a_timeout_denial():
    with anyio.fail_after(2):
        assert await ask(SilentApprover(), REQUEST, 0.05) == ApprovalOutcome(False, "timeout")


async def test_ask_turns_an_approver_error_into_a_denial():
    outcome = await ask(CrashingApprover(), REQUEST, 1.0)
    assert outcome == ApprovalOutcome(False, "approver error: OSError")


@pytest.mark.parametrize("answer", ["yes", 1, None, ApprovalOutcome("yes", "approved")])
async def test_ask_only_accepts_an_outcome_whose_approved_is_exactly_true(answer):
    class Odd:
        async def request(self, request):
            return answer

    assert (await ask(Odd(), REQUEST, 1.0)).approved is False


@pytest.fixture
def tty():
    """A pseudo-terminal: write to `keyboard` to type, the approver reads `screen`."""
    keyboard, screen = os.openpty()
    yield keyboard, screen
    os.close(keyboard)
    os.close(screen)


def on_terminal(screen: int, timeout: float = 0.3) -> tuple[TerminalApprover, io.StringIO]:
    output = io.StringIO()
    approver = TerminalApprover(
        timeout,
        read_line=functools.partial(read_line_from_stdin, fd=screen),
        discard_input=functools.partial(discard_pending_input, screen),
        output=output,
    )
    return approver, output


@pytest.mark.parametrize("typed", [b"yes\n", b"y\nyes\nyes\n", b"yes"])
async def test_input_typed_before_the_prompt_does_not_approve_it(tty, typed):
    keyboard, screen = tty
    os.write(keyboard, typed)
    approver, _ = on_terminal(screen)
    assert await approver.request(REQUEST) == ApprovalOutcome(False, "timeout")


async def test_a_late_yes_to_one_prompt_does_not_approve_the_next(tty):
    keyboard, screen = tty
    approver, _ = on_terminal(screen)
    assert await approver.request(REQUEST) == ApprovalOutcome(False, "timeout")
    os.write(keyboard, b"yes\n")  # typed after the denial
    assert await approver.request(REQUEST) == ApprovalOutcome(False, "timeout")


def test_a_yes_typed_after_the_discard_is_read(tty):
    keyboard, screen = tty
    os.write(keyboard, b"stale\n")
    discard_pending_input(screen)
    os.write(keyboard, b"yes\n")
    assert read_line_from_stdin(1.0, fd=screen) == "yes"
    assert read_line_from_stdin(0.05, fd=screen) is None


def test_pending_input_on_a_pipe_is_discarded_too():
    read_end, write_end = os.pipe()
    try:
        os.write(write_end, b"yes\nyes\n")
        discard_pending_input(read_end)
        assert read_line_from_stdin(0.05, fd=read_end) is None
    finally:
        os.close(read_end)
        os.close(write_end)


async def test_input_is_discarded_before_the_prompt_is_shown():
    events = []

    class Screen(io.StringIO):
        def write(self, text):
            events.append("shown")
            return super().write(text)

    def read_line(limit):
        events.append("read")
        return "yes\n"

    approver = TerminalApprover(
        30.0, read_line=read_line, discard_input=lambda: events.append("discard"), output=Screen()
    )
    assert (await approver.request(REQUEST)).approved is True
    assert events[0] == "discard"
    assert events.index("discard") < events.index("shown") < events.index("read")
    assert events.count("discard") == 1


async def test_the_prompt_rings_the_terminal_bell():
    approver, output, _ = terminal("no\n")
    await approver.request(REQUEST)
    assert output.getvalue().startswith("\a")
    assert output.getvalue().count("\a") == 1
