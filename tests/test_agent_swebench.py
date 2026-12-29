"""Tests for agent_swebench, without Docker nor LLM."""

from pathlib import Path
from typing import cast

import pytest

import agent_swebench
from agent_swebench import (
    build_task_prompt,
    server_environment,
    with_container_patch,
)
from src.core.exceptions import DockerError
from src.models.models_private import CommandResult
from src.models.models_public import SolutionOutput, SWEBenchTaskInput
from src.tools.docker_manager import DockerManager

PATCH = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n"


class FakeDocker:
    """Answer every command with the same result."""

    def __init__(self, result: CommandResult | Exception) -> None:
        self.result = result

    def exec_shell(self, command: str, use_conda: bool) -> CommandResult:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def finish(
    result: CommandResult | Exception,
    success: bool = True,
    error: str | None = None,
    submitted: str = "not a patch",
) -> SolutionOutput:
    solution = SolutionOutput(
        task_id="a__a-1",
        benchmark="swebench",
        success=success,
        solution=submitted,
        iterations=1,
        total_requests=1,
        total_input_tokens=1,
        total_output_tokens=1,
        total_time_seconds=1.0,
        error=error,
    )
    return with_container_patch(
        solution, cast(DockerManager, FakeDocker(result))
    )


def make_task(hints: str) -> SWEBenchTaskInput:
    return SWEBenchTaskInput(
        instance_id="a__a-1",
        problem_statement="It crashes.",
        docker_image="image",
        eval_script="true",
        hints_text=hints,
    )


def test_a_submitted_patch_is_kept() -> None:
    submitted = PATCH + "+submitted\n"

    output = finish(CommandResult(stdout=PATCH), submitted=submitted)

    assert output.solution == submitted
    assert output.success


def test_the_container_patch_replaces_an_answer_that_is_not_one() -> None:
    output = finish(CommandResult(stdout=PATCH))

    assert output.solution == PATCH
    assert output.success


def test_the_work_of_an_unfinished_run_is_delivered() -> None:
    output = finish(CommandResult(stdout=PATCH), False, "limit reached", "")

    assert output.solution == PATCH
    assert not output.success
    assert output.error == "limit reached"


def test_an_empty_patch_is_not_a_success() -> None:
    output = finish(CommandResult(stdout=""))

    assert output.solution == ""
    assert not output.success
    assert output.error


@pytest.mark.parametrize(
    "failure", [DockerError("gone"), CommandResult(exit_code=1)]
)
def test_an_unreadable_container_keeps_the_final_answer(
    failure: CommandResult | Exception,
) -> None:
    assert finish(failure).solution == "not a patch"


def test_prompt_shows_the_hints_only_if_any() -> None:
    assert build_task_prompt(make_task("")) == "Issue:\nIt crashes."
    assert "Hints:" not in build_task_prompt(make_task(" \n"))
    assert "Hints:\nlook here" in build_task_prompt(make_task("look here"))


def test_server_gets_docker_settings_but_no_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DOCKER_HOST", "unix:///run/user/1/docker.sock")
    monkeypatch.setenv("GEMINI_API_KEYS", "secret")

    environment = server_environment("box", Path("/tmp/eval.sh"))

    assert environment["AGENT_SMITH_CONTAINER"] == "box"
    assert environment["AGENT_SMITH_EVAL_SCRIPT"] == "/tmp/eval.sh"
    assert environment["DOCKER_HOST"] == "unix:///run/user/1/docker.sock"
    assert "GEMINI_API_KEYS" not in environment


def test_limits_are_those_of_the_grader() -> None:
    assert agent_swebench.MAX_ITERATIONS == 30
    assert agent_swebench.MAX_INPUT_TOKENS == 300_000
    assert agent_swebench.MAX_OUTPUT_TOKENS == 10_000


def test_the_instructions_agree_with_the_sandbox() -> None:
    """The sandbox has neither /testbed nor /tmp: only the tools do."""
    instructions = agent_swebench.SWEBENCH_INSTRUCTIONS

    assert "Never use open()" in instructions
    assert "Do not write a script" in instructions
    assert "/tmp" not in instructions
