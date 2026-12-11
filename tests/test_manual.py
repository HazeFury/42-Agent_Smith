"""Tests of the sandbox manual."""

import re

from agent_mbpp import MBPP_INSTRUCTIONS
from mbpp_tools import RUN_TESTS_SCHEMA, run_tests
from src.core.manual import format_manual
from src.core.prompt import SYSTEM_PROMPT, PromptManager
from src.models.models_public import SandboxConfig
from src.sandbox import SandboxRunner


def test_manual_describes_any_tool() -> None:
    tool = {
        "name": "search",
        "description": "Search\n  the code.",
        "inputSchema": {
            "properties": {
                "pattern": {"type": "string"},
                "limit": {"type": "integer"},
            },
            "required": ["pattern"],
        },
    }

    manual = format_manual([tool])

    assert manual.endswith(
        "- search(pattern: string, limit: integer (optional)): "
        "Search the code."
    )


def test_manual_accepts_a_tool_with_a_name_only() -> None:
    assert format_manual([{"name": "ping"}]).endswith("- ping(): ")


def test_manual_is_added_to_the_system_prompt() -> None:
    manual = format_manual([RUN_TESTS_SCHEMA])

    prompt = PromptManager(manual).build_system_prompt()

    assert prompt.startswith(SYSTEM_PROMPT)
    assert "run_tests(code: string, test_list: array[string])" in prompt


def test_system_prompt_names_no_tool() -> None:
    assert "run_tests" not in SYSTEM_PROMPT


def test_prompt_example_runs_in_the_sandbox() -> None:
    match = re.search(r"```python\n(.*?)```", MBPP_INSTRUCTIONS, re.DOTALL)
    assert match

    with SandboxRunner(SandboxConfig(), {"run_tests": run_tests}) as box:
        result = box.execute(match.group(1))

    assert result.is_final_answer, result.output
