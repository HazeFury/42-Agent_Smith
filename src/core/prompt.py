SYSTEM_PROMPT = '''You solve Python programming tasks step by step.

Each turn, write a short Thought, then exactly one Python code block, \
then stop:

Thought: <your reasoning>
```python
<your code>
```<end_code>

You will then receive the result of your code as an Observation.
Use print() to see values.

When your solution is ready, submit the complete function code as a string:

```python
final_answer("""def add(a, b):
    return a + b""")
```<end_code>'''


class PromptManager:
    def build_system_prompt(self) -> str:
        return SYSTEM_PROMPT

    def format_observation(self, output: str, feedback: str = "") -> str:
        """Build the message sent back to the LLM after an execution.

        Args:
            output: Sandbox output, which already reports errors, timeouts
                and truncation.
            feedback: Warning about how the response was interpreted.
        """
        if not output.strip():
            output = "(no output: use print() to see values)"
        parts = [f"Observation:\n{output}"]
        if feedback:
            parts.append(feedback)
        return "\n".join(parts)

    def format_extraction_failure(self, reason: str) -> str:
        """Build the message sent when no code could be executed."""
        return f"Observation:\n{reason}"
