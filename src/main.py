"""Application main entry point for Agent Smith."""

import os
import sys
from pathlib import Path
from dotenv import load_dotenv
from src.core.extraction import CodeExtractor
from src.core.logger import get_logger
from src.core.loop import AgentLoop
from src.core.prompt import PromptManager
from src.llm.openai_compatible import OpenAICompatibleClient
from src.models.models_private import AgentLimits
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


def test_loop() -> None:
    task_id = sys.argv[1]
    task = MBPPTaskInput.model_validate_json(
        Path(f"evaluations/task_{task_id}.json").read_text()
    )
    load_dotenv()
    keys_str = os.getenv("GEMINI_API_KEYS", "")
    #   `gemini-3.5-flash-lite` 10/10
    #   `gemini-3.1-flash-lite` 9/10
    #   `gemini-3-flash-preview` 9/10

    # keys_str = os.getenv("GROCK_API_KEYS") # !!1000 tokens de sortie/min

    # keys_str = os.getenv("COHERE_API_KEYS")
    #   `command-a-03-2025` 9/10
    # | `north-mini-code-1.0` 6/10
    # | `command-a-plus-05-2026` 6/10
    # | `command-r7b-12-2024` 7/10
    # | `command-a-reasoning-08-2025` 5/10

    # keys_str = os.getenv("OPENROUTER_API_KEYS")
    #   nemotron-3-ultra-550b-a55b 8/10
    #   nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free` 5/10
    #   `cohere/north-mini-code:free` failed
    #   `nvidia/nemotron-3.5-lightning:free` failed
    #   `recursive/flint-v1.0:free`
    #   `inclusionai/ling-3.2-flash:free`

    # keys_str = os.getenv("CLOUDFLARE_API_KEY")
    # count_id = os.getenv("CLOUDFLARE_COUNT_ID")
    #   `@cf/qwen/qwen2.5-coder-32b-instruct` 9/10
    #   `@cf/nvidia/nemotron-3-120b-a12b` agent error
    #   `@cf/meta/llama-3.3-70b-instruct-fp8-fast` 6/10
    #   `@cf/qwen/qwen3.8-27b` 9/10
    #   `@cf/openai/gpt-oss-20b` agent error sur tous les modèles...
    #   `@cf/openai/gpt-oss-120b`
    #   `@cf/google/gemma-4-26b-a4b-it`

    # keys_str = os.getenv("NVIDIA_API_KEYS")
    #   nvidia/nemotron-3.5-bolt-e4b 8/10
    #   nvidia/nemotron-3-ultra-550b-a55b 9/10
    #   `poolside/laguna-xs-2.1` 9/10
    #   `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` 6/10
    #   `nvidia/nemotron-3.5-lightning-30b-a3b`metrics!
    #   `google/gemma-4-31b-it` agenterror
    #   `meta/muse-glimmer-30b` agenterror
    #   `moonshotai/kimi-k3.1-pro` agenterror

    # keys_str = os.getenv("MISTRAL_API_KEY_3")
    # rotation rapide des clés nécéssaire
    #   codestral-2508 4/4 puis agenterror
    #   mistral-medium-3.5 agenterror
    #   mistral-small-2603 agenterror
    #   ministral-14b-2512 1/1 puis agenterror
    #   ministral-8b-2512 4/10 agenterror
    #   ministral-3b-2512

    api_key = keys_str.split(",")[0].strip().strip('"')

    if not api_key:
        logger.error("GEMINI_API_KEYS is missing: add it to the .env file.")
        return

    # The sandbox worker is a fork: creating it before the HTTP client keeps
    # open connections out of the first worker only. A worker restarted after
    # a timeout or a crash inherits them.
    sandbox_config = SandboxConfig()
    with SandboxRunner(sandbox_config) as sandbox:
        llm_client = OpenAICompatibleClient(
            model_name="gemini-3.5-flash-lite",
            base_url=(
                "https://generativelanguage.googleapis.com/v1beta/openai"
            ),
            api_key=api_key,
        )
        # llm_client = OpenAICompatibleClient(
        #             model_name="openai/gpt-oss-120b",
        #             base_url=(
        #                 "https://api.groq.com/openai/v1"
        #             ),
        #             api_key=api_key,
        #         )
        # llm_client = OpenAICompatibleClient(
        #             model_name="command-a-reasoning-08-2025",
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
        #             model_name="moonshotai/kimi-k3.1-pro",
        #             base_url=(
        #                 "https://integrate.api.nvidia.com/v1"
        #             ),
        #             api_key=api_key,
        #         )
        # llm_client = OpenAICompatibleClient(
        #     model_name="ministral-3b-2512",
        #     base_url="https://api.mistral.ai/v1",
        #     api_key=api_key,
        # )
        try:
            limits = AgentLimits(
                max_input_tokens=6000,
                max_output_tokens=1500,
                sandbox_timeout_seconds=(
                    sandbox_config.max_execution_time_seconds
                ),
            )
            agent = AgentLoop(
                limits, llm_client, sandbox, CodeExtractor(), PromptManager()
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
    Path(f"evaluations/solution_{task_id}.json").write_text(
        output.model_dump_json(indent=2)
    )


if __name__ == "__main__":
    test_loop()
