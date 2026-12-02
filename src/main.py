"""Application main entry point for Agent Smith."""

import os
from pathlib import Path
from dotenv import load_dotenv
from src.core.extraction import CodeExtractor
from src.core.logger import get_logger
from src.core.loop import AgentLoop
from src.core.prompt import PromptManager
from src.llm.openai_compatible import OpenAICompatibleClient
from src.models.models_public import SandboxConfig, MBPPTaskInput
from src.sandbox import SandboxRunner

logger = get_logger(__name__)


def build_task_prompt(task: MBPPTaskInput) -> str:
    tests = "\n".join(task.test_imports + task.test_list)
    return (
        f"{task.task_definition}\n\n"
        f"Function signature:\n{task.function_definition}\n\n"
        f"Your function must pass these tests:\n{tests}\n\n"
        "Submit it with final_answer."
    )


def main() -> None:
    """Run an end-to-end MBPP agent loop test from task.json."""
    task = MBPPTaskInput.model_validate_json(Path(
        "task.json").read_text()
    )
    load_dotenv()
    keys_str = os.getenv("GEMINI_API_KEYS")
    # keys_str = os.getenv("GROCK_API_KEYS")
    # keys_str = os.getenv("COHERE_API_KEYS")
    # keys_str = os.getenv("COHERE_API_KEYS")
    # keys_str = os.getenv("OPENROUTER_API_KEYS")
    # keys_str = os.getenv("CLOUDFLARE_API_KEY")
    # count_id = os.getenv("CLOUDFLARE_COUNT_ID")
    # keys_str = os.getenv("NVIDIA_API_KEYS")

    if not keys_str:
        logger.error("GEMINI_API_KEYS is missing: add it to the .env file.")
        return

    api_key = keys_str.split(",")[0].strip().strip('"')

    if not api_key:
        logger.error("GEMINI_API_KEYS is missing: add it to the .env file.")
        return

    # The sandbox worker runs in a spawned isolated process with its
    # environment cleared and tools relayed over JSON IPC.
    with SandboxRunner(SandboxConfig()) as sandbox:
        llm_client = OpenAICompatibleClient(
            model_name="gemini-3.5-flash-lite",
            base_url=(
                "https://generativelanguage.googleapis.com/v1beta/openai"
            ),
            api_key=api_key,
        )
        # llm_client = OpenAICompatibleClient(
        #             model_name="@openai/gpt-oss-120b",
        #             base_url=(
        #                 "https://api.groq.com/openai/v1"
        #             ),
        #             api_key=api_key,
        #         )
        # llm_client = OpenAICompatibleClient(
        #             model_name="command-a-03-2025",
        #             base_url=(
        #                 "https://api.cohere.ai/compatibility/v1"
        #             ),
        #             api_key=api_key,
        #         )
        # llm_client = OpenAICompatibleClient(
        #             model_name="cohere/north-mini-code:free",
        #             base_url=(
        #                 "https://openrouter.ai/api/v1"
        #             ),
        #             api_key=api_key,
        #         )
        # llm_client = OpenAICompatibleClient(
        #             model_name="@cf/qwen/qwen2.5-coder-32b-instruct",
        #             base_url=(
        #                 f"https://api.cloudflare.com/client/v4/accounts/{count_id}/ai/v1"
        #             ),
        #             api_key=api_key,
        #         )
        # llm_client = OpenAICompatibleClient(
        #             model_name="nvidia/nemotron-3.5-bolt-e4b",
        #             base_url=(
        #                 "https://integrate.api.nvidia.com/v1"
        #             ),
        #             api_key=api_key,
        #         )
        try:
            agent = AgentLoop(
                llm_client, sandbox, CodeExtractor(), PromptManager()
            )
            print("Running the agent loop...")
            output = agent.run(
                str(task.task_id), "mbpp", build_task_prompt(task)
            )
            if output.error:
                print(f"error: {output.error}")
        finally:
            llm_client.close()

    print(f"\nsuccess={output.success} iterations={output.iterations}")
    print(
        f"tokens: in={output.total_input_tokens} "
        f"out={output.total_output_tokens} "
        f"time={output.total_time_seconds:.1f}s"
    )
    for step in output.steps:
        print(f"\n--- step {step.step} ({step.model_name}) ---")
        print("LLM output:\n", step.llm_output)
        print("Sandbox input:\n", step.sandbox_input)
        print("Sandbox output:\n", step.sandbox_output)
    print("\n--- solution ---")
    print(output.solution)
    Path("solution.json").write_text(output.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
