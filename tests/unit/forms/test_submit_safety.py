"""No model-reachable click submits an application, and the tool loop leaves no transcript on disk."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, TypedDict

import pytest
from langgraph.graph import END, START, StateGraph

from job_automation.forms.application.toolbox import FormToolbox, SecretVault
from job_automation.forms.ports import FormToolLoopOutcome, FormToolLoopRequest
from job_automation.orchestration.form_graph import LangGraphFormToolLoop
from job_automation.orchestration.run_graph import open_sqlite_checkpointer
from job_automation.shared.llm import LLMToolRequest, LLMToolResponse, ToolCallItem
from tests.support.forms_rig import _field, _form, _Rig, _sync
from tests.support.html_page import HtmlPage


def _toolbox(tmp_path: Path, page: HtmlPage, vault: SecretVault | None = None) -> FormToolbox:
    return FormToolbox(site="s", page=page, candidate=_Rig(tmp_path).candidate, vault=vault)


_APPLICATION = _form(
    _field("cv", "Resume", typ="file"), _field("why", "Why us?"),
    '<button id="go">Create account and continue</button><button id="si" type="button">Sign in</button>',
    final=True,
)  # fmt: skip


@pytest.mark.parametrize("control", ["go", "si"])
@_sync
async def test_click_auth_control_is_refused_on_the_final_application_page(tmp_path: Path, control: str) -> None:
    page = HtmlPage([_APPLICATION])
    result = await _toolbox(tmp_path, page).click_auth_control(control)
    assert result == {"ok": False, "error": "final_application_page"} and page.clicked_auth == []


@_sync
async def test_a_control_labelled_submit_application_is_never_clicked(tmp_path: Path) -> None:
    page = HtmlPage([_form('<button id="go">Submit application and create account</button>')])
    result = await _toolbox(tmp_path, page).click_auth_control("go")
    assert result["error"] == "final_application_page" and page.clicked_auth == []


@_sync
async def test_other_auth_paths_are_refused_on_the_final_application_page_too(tmp_path: Path) -> None:
    vault = SecretVault()
    handle, code = vault.store_credential("s3cret-pass"), vault.store_otp("123456")
    page = HtmlPage([_APPLICATION])
    toolbox = _toolbox(tmp_path, page, vault)
    assert (await toolbox.fill_auth_credentials(handle, "go"))["error"] == "final_application_page"
    assert (await toolbox.apply_email_verification_code(code, "go"))["error"] == "final_application_page"
    assert page.clicked_auth == [] and page.codes == [] and page.auth_filled == []


@_sync
async def test_a_sign_in_page_with_a_submit_button_still_works(tmp_path: Path) -> None:
    page = HtmlPage([_form(
        _field("em", "Email"), _field("pw", "Password", typ="password"), '<button id="go">Sign in</button>',
        "<button>Submit</button>", final=True, auth=True,
    ), _form(final=True)])  # fmt: skip
    assert (await _toolbox(tmp_path, page).click_auth_control("go"))["ok"] is True


class _Model:
    def __init__(self) -> None:
        self.turns = 0

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        self.turns += 1
        if self.turns == 1:
            return LLMToolResponse(content="", tool_calls=(ToolCallItem(id="1", name="inspect_page", arguments={}),))
        return LLMToolResponse(content="done", tool_calls=())


class _State(TypedDict):
    status: str


def test_tool_loop_inside_a_checkpointed_run_stores_no_transcript(tmp_path: Path) -> None:
    toolbox = _toolbox(tmp_path, HtmlPage([_form(_field("q", "zz-transcript-marker"))]))
    loop = LangGraphFormToolLoop(_Model())

    def fill(_: _State) -> dict[str, Any]:
        request = FormToolLoopRequest(site="s", posting_title="t", company="c")
        outcome: FormToolLoopOutcome = asyncio.run(loop.run(request, toolbox))
        return {"status": outcome.status}

    builder = StateGraph(_State)
    builder.add_node("fill", fill)  # type: ignore[arg-type]  # a plain node
    builder.add_edge(START, "fill")
    builder.add_edge("fill", END)
    saver = open_sqlite_checkpointer(tmp_path / "run-state.db")
    graph = builder.compile(checkpointer=saver)
    state = graph.invoke({"status": ""}, {"configurable": {"thread_id": "run-1"}})
    assert state["status"] == "completed"
    stored = b""
    for table in ("checkpoints", "writes"):
        for row in saver.conn.execute(f"SELECT * FROM {table}"):  # noqa: S608
            stored += b"".join(v if isinstance(v, bytes) else str(v).encode() for v in row)
    saver.conn.close()
    assert b"run-1" in stored and b"zz-transcript-marker" not in stored and b"inspect_page" not in stored
