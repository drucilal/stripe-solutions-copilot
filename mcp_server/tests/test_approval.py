import io

import anyio
import pytest

from fakes import CrashingApprover, ScriptedApprover, SilentApprover
from policy_gateway.approval import (
    ApprovalOutcome,
    ApprovalRequest,
    TerminalApprover,
    ask,
    format_request,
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

    return TerminalApprover(timeout, read_line=read_line, output=output), output, seen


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
