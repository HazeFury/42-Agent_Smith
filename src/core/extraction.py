"""Find the Python code to run in the output of the LLM."""

import json
import re
from abc import ABC, abstractmethod
from typing import Any

from src.core.exceptions import CodeExtractionError
from src.core.logger import get_logger
from src.models.models_private import CodeExtractionResult

logger = get_logger(__name__)

# The error messages show these examples to the LLM.
_JSON_EXAMPLE = (
    '<tool_call>{"name": "read_file", "arguments": {"filepath": "a.py"}}'
    "</tool_call>"
)
_REACT_EXAMPLE = 'Action: read_file\nAction Input: {"filepath": "a.py"}'


def build_tool_call(name: str, arguments: dict[str, Any]) -> str:
    """Write a tool call as Python code.

    The XML, JSON and ReAct formats are all converted to Python, so the sandbox
    only has to run Python code.

    Example:
        build_tool_call("read_file", {"filepath": "main.py"}) returns:

        result = read_file(filepath='main.py')
        print(result)

    Args:
        name: Name of the tool.
        arguments: Arguments of the call, decoded from the LLM output.

    Returns:
        The call, then a print() so that the LLM sees the result.

    Raises:
        CodeExtractionError: If a name is not a valid Python name.
    """
    if not name.isidentifier():
        raise CodeExtractionError(
            f"Invalid tool name {name!r}: it must be a valid Python "
            "identifier. Your tool call was not executed."
        )
    for key in arguments:
        if not key.isidentifier():
            raise CodeExtractionError(
                f"Invalid argument name {key!r} for tool {name!r}: it must "
                "be a valid Python identifier. Your tool call was not "
                "executed."
            )
    args = ", ".join(
        f"{key}={repr(value)}" for key, value in arguments.items()
    )
    return f"result = {name}({args})\nprint(result)"


class BaseExtractor(ABC):
    """Base class of the extractors. There is one per format."""

    @abstractmethod
    def extract(self, text: str) -> CodeExtractionResult | None:
        """Extract the code to run.

        Args:
            text: Raw output of the LLM.

        Returns:
            The code, or None if the text does not use this format.
        """


class MarkdownExtractor(BaseExtractor):
    """Extract a Python block: ```python ... ```."""

    # Group 1 is the language, group 2 is the code.
    _BLOCK = re.compile(r"```([^\n]*)\n(.*?)```", re.DOTALL)
    # An empty tag is a block without a language.
    _PYTHON_TAGS = ("", "python", "py", "python3")
    _OPENING = re.compile(
        r"```(?:" + "|".join(t for t in _PYTHON_TAGS if t) + r")?[ \t]*\n",
        re.IGNORECASE,
    )
    _END_CODE = "<end_code>"

    def extract(self, text: str) -> CodeExtractionResult | None:
        """Return the first Python block, or None."""
        text = text.replace("\r\n", "\n")

        blocks = list(self._BLOCK.finditer(text))
        python_blocks = [
            b
            for b in blocks
            if b.group(1).strip().lower() in self._PYTHON_TAGS
        ]

        if python_blocks:
            code = python_blocks[0].group(2)
            truncated = False
            ignored = len(python_blocks) - 1
            # A block that is still open after the last one is ignored too.
            if self._OPENING.search(text, python_blocks[-1].end()):
                ignored += 1
        else:
            # No complete block: look for one that was not closed.
            last_block_end = blocks[-1].end() if blocks else 0
            new_block_opening = self._OPENING.search(text, last_block_end)
            if not new_block_opening:
                return None
            # The LLM may write <end_code> without closing the block.
            code = text[new_block_opening.end() :].split(self._END_CODE)[0]
            truncated = True
            ignored = 0

        code_result = CodeExtractionResult(
            code=code,
            source_format="markdown",
            truncated=truncated,
            ignored_blocks=ignored,
        )

        return code_result


class XMLExtractor(BaseExtractor):
    """Extract an XML tool call, in the Anthropic style.

    Example:
        <invoke name="read_file">
        <parameter name="filepath">main.py</parameter></invoke>
    """

    _INVOKE = re.compile(r'<invoke name="([^"]+)">(.*?)</invoke>', re.DOTALL)
    _PARAMETER = re.compile(
        r'<parameter name="([^"]+)">(.*?)</parameter>', re.DOTALL
    )

    def extract(self, text: str) -> CodeExtractionResult | None:
        """Return the first tool call as Python code, or None."""
        match = self._INVOKE.search(text)
        if not match:
            return None
        name = match.group(1)
        parameters = dict(self._PARAMETER.findall(match.group(2)))

        code = build_tool_call(name, parameters)

        code_extracted = CodeExtractionResult(
            code=code,
            source_format="xml",
            ignored_blocks=len(self._INVOKE.findall(text)) - 1,
        )

        return code_extracted


class JSONExtractor(BaseExtractor):
    """Extract a JSON tool call, in the Hermes style.

    Example:
        <tool_call>{"name": "read_file", "arguments": {...}}</tool_call>
    """

    _TOOL_CALL = re.compile(r"<tool_call>(.*?)</tool_call>", re.DOTALL)

    @staticmethod
    def _error(detail: str) -> CodeExtractionError:
        """Build an error that shows the expected format to the LLM."""
        return CodeExtractionError(
            f"{detail} Your tool call was not executed. "
            f"Expected: {_JSON_EXAMPLE}"
        )

    def extract(self, text: str) -> CodeExtractionResult | None:
        """Return the first tool call as Python code, or None."""
        match = self._TOOL_CALL.search(text)

        if not match:
            return None

        json_call_tool = match.group(1)
        try:
            call_tool_dict = json.loads(json_call_tool)
        except json.JSONDecodeError as e:
            raise self._error(f"Invalid JSON inside <tool_call>: {e}.") from e

        if not isinstance(call_tool_dict, dict):
            raise self._error(
                "The content of <tool_call> must be a JSON object."
            )

        if "name" not in call_tool_dict:
            raise self._error("Missing key 'name' in <tool_call>.")

        name = call_tool_dict["name"]
        if not isinstance(name, str):
            raise self._error("Key 'name' in <tool_call> must be a string.")

        arguments = call_tool_dict.get("arguments", {})
        if not isinstance(arguments, dict):
            raise self._error(
                "Key 'arguments' in <tool_call> must be a JSON object."
            )

        code = build_tool_call(name, arguments)

        code_extracted = CodeExtractionResult(
            code=code,
            source_format="json",
            ignored_blocks=len(self._TOOL_CALL.findall(text)) - 1,
        )

        return code_extracted


class ReActExtractor(BaseExtractor):
    """Extract a tool call in the ReAct format.

    Example:
        Action: read_file
        Action Input: {"filepath": "main.py"}
    """

    _ACTION = re.compile(r"^Action:[ \t]*(.+?)[ \t]*$", re.MULTILINE)
    _ACTION_INPUT = re.compile(r"^Action Input:[ \t]*", re.MULTILINE)

    @staticmethod
    def _error(detail: str) -> CodeExtractionError:
        """Build an error that shows the expected format to the LLM."""
        return CodeExtractionError(
            f"{detail} Your action was not executed. "
            f"Expected:\n{_REACT_EXAMPLE}"
        )

    def extract(self, text: str) -> CodeExtractionResult | None:
        """Return the first action as Python code, or None."""
        match = self._ACTION.search(text)
        if not match:
            return None
        name = match.group(1)

        match_arguments_key = self._ACTION_INPUT.search(text, match.end())
        if not match_arguments_key:
            arguments: dict[str, Any] = {}
        else:
            # raw_decode ignores the text after the JSON. json.loads would
            # fail.
            try:
                data, _ = json.JSONDecoder().raw_decode(
                    text[match_arguments_key.end() :].lstrip()
                )
            except json.JSONDecodeError as e:
                raise self._error(
                    f"Invalid JSON in 'Action Input': {e}."
                ) from e
            if not isinstance(data, dict):
                raise self._error("'Action Input' must be a JSON object.")
            arguments = data

        code = build_tool_call(name, arguments)

        code_extracted = CodeExtractionResult(
            code=code,
            source_format="react",
            ignored_blocks=len(self._ACTION.findall(text)) - 1,
        )

        return code_extracted


class CodeExtractor:
    """Try each extractor in order and use the first result."""

    def __init__(self, extractors: list[BaseExtractor] | None = None) -> None:
        """Store the extractors.

        Args:
            extractors: Extractors to try, in order. None uses the four
                formats.
        """
        self.extractors: list[BaseExtractor] = (
            extractors
            if extractors is not None
            else [
                MarkdownExtractor(),
                XMLExtractor(),
                JSONExtractor(),
                ReActExtractor(),
            ]
        )

    def extract(self, text: str) -> CodeExtractionResult:
        """Extract the code to run from the output of the LLM.

        Args:
            text: Raw output of the LLM.

        Returns:
            The code found by the first extractor that matches.

        Raises:
            CodeExtractionError: If no code is found, or if a tool call is
                malformed.
        """
        for extractor in self.extractors:
            result = extractor.extract(text)
            if result is not None:
                return result
        # Only in the logs: the LLM already knows what it wrote.
        logger.warning(f"No code found. Response starts with: {text[:200]!r}")
        raise CodeExtractionError(
            "No executable code found in your response, so nothing was "
            "executed. Write your reasoning, then exactly one Python code "
            "block:\n```python\n# your code\n```"
        )
