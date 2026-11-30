"""Moteur agentique : boucle Thought -> Code -> Observation et prompts."""

from proposition_beta.core.loop import AgentLoop, BenchmarkLimits
from proposition_beta.core.prompt import PromptManager

__all__ = ["AgentLoop", "BenchmarkLimits", "PromptManager"]
