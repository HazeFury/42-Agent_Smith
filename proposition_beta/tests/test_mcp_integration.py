"""Cycle de vie MCP : la sandbox possede le client et expose ses outils.

Le sujet place le client MCP dans la sandbox : c'est elle qui se connecte,
decouvre les outils, les expose comme fonctions Python et ferme la session.
Les outils restent dans un domaine de securite distinct : ils s'executent
hors du bac a sable et echappent a son timeout.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, Iterable, Iterator, List

import pytest

from proposition_beta.sandbox import SandboxConfig, SandboxRunner
from proposition_beta.sandbox.core import SandboxStartupError
from proposition_beta.sandbox.mcp import MCPToolDefinition, build_tool_manual
from src.core.exceptions import MCPCommunicationError

SCRATCH = "/tmp/agent"

READ_FILE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "filepath": {"type": "string", "description": "Absolute path"},
        "start_line": {"type": "integer", "description": "First line"},
    },
    "required": ["filepath"],
}


class FakeMCPServerClient:
    """Doublure de client MCP conforme au contrat ``MCPClient``."""

    def __init__(
        self,
        tools: List[Dict[str, Any]] | None = None,
        fail_on_connect: bool = False,
        slow_seconds: float = 0.0,
    ) -> None:
        """Preparer la doublure et ses compteurs d'appels."""
        self._tools = tools if tools is not None else [
            {
                "name": "read_file",
                "description": "Read a file with line numbers.",
                "inputSchema": READ_FILE_SCHEMA,
            },
            {
                "name": "run_tests",
                "description": "Execute the evaluation script.",
                "inputSchema": {"type": "object", "properties": {}},
            },
        ]
        self._fail_on_connect = fail_on_connect
        self._slow_seconds = slow_seconds
        self.transport: str | None = None
        self.target: str | None = None
        self.calls: List[tuple[str, Dict[str, Any]]] = []
        self.closed = False

    async def connect_stdio(self, command: str) -> None:
        """Simuler l'ouverture d'une session stdio."""
        if self._fail_on_connect:
            raise ConnectionRefusedError("server did not start")
        self.transport, self.target = "stdio", command

    async def connect_http(self, url: str) -> None:
        """Simuler l'ouverture d'une session streamable HTTP."""
        if self._fail_on_connect:
            raise ConnectionRefusedError("unreachable")
        self.transport, self.target = "http", url

    async def list_tools(self) -> Iterable[Any]:
        """Rendre les schemas d'outils du serveur simule."""
        return list(self._tools)

    async def call_tool(self, name: str, arguments: Dict[str, Any]) -> Any:
        """Executer l'outil simule."""
        self.calls.append((name, dict(arguments)))
        if self._slow_seconds:
            await asyncio.sleep(self._slow_seconds)
        if name == "boom":
            raise RuntimeError("tool exploded")
        if name == "run_tests":
            return "3 passed"
        return f"{name}:{sorted(arguments.items())}"

    async def close(self) -> None:
        """Marquer la session comme fermee."""
        self.closed = True


@pytest.fixture(scope="module", autouse=True)
def scratch_directory() -> Iterator[None]:
    """Garantir l'existence du repertoire de travail autorise."""
    os.makedirs(SCRATCH, exist_ok=True)
    yield


def make_config(timeout: int = 5) -> SandboxConfig:
    """Configuration courte pour les tests."""
    return SandboxConfig(
        max_execution_time_seconds=timeout,
        allowed_directories=[SCRATCH],
    )


class TestOwnership:
    """La sandbox detient le client, elle ne le recoit pas en pieces."""

    def test_sandbox_connects_and_exposes_tools(self) -> None:
        """connect_mcp ouvre la session puis publie les outils."""
        client = FakeMCPServerClient()
        with SandboxRunner(make_config(), mcp_client=client) as box:
            tools = box.connect_mcp(stdio="python mcp_tools_swebench.py")

            assert client.transport == "stdio"
            assert client.target == "python mcp_tools_swebench.py"
            assert [tool.name for tool in tools] == ["read_file", "run_tests"]

            result = box.execute(
                "print(read_file(filepath='/testbed/a.py'))"
            )

        assert result.success
        assert "read_file:[('filepath', '/testbed/a.py')]" in result.stdout
        assert client.calls == [
            ("read_file", {"filepath": "/testbed/a.py"})
        ]

    def test_http_transport_is_supported(self) -> None:
        """Le transport streamable HTTP est accepte comme stdio."""
        client = FakeMCPServerClient()
        with SandboxRunner(make_config(), mcp_client=client) as box:
            box.connect_mcp(http="http://127.0.0.1:8000/mcp")
            assert client.transport == "http"
            assert box.execute("print(run_tests())").stdout.strip() == (
                "3 passed"
            )

    def test_close_closes_the_mcp_session(self) -> None:
        """Fermer la sandbox ferme aussi la session MCP."""
        client = FakeMCPServerClient()
        box = SandboxRunner(make_config(), mcp_client=client)
        box.connect_mcp(stdio="python mcp_tools_mbpp.py")
        assert client.closed is False

        box.close()

        assert client.closed is True

    def test_connect_without_client_is_explicit(self) -> None:
        """Sans client confie, l'erreur nomme la cause."""
        with SandboxRunner(make_config()) as box:
            with pytest.raises(SandboxStartupError, match="No MCP client"):
                box.connect_mcp(stdio="python mcp_tools_mbpp.py")

    def test_connection_failure_is_typed(self) -> None:
        """Une panne de transport devient MCPCommunicationError."""
        client = FakeMCPServerClient(fail_on_connect=True)
        with SandboxRunner(make_config(), mcp_client=client) as box:
            with pytest.raises(MCPCommunicationError):
                box.connect_mcp(stdio="python broken_server.py")


class TestSecurityDomains:
    """Le client vit hors du domaine restreint, pas dedans."""

    def test_mcp_client_is_not_reachable_from_sandboxed_code(self) -> None:
        """Le code du LLM ne voit que des proxys, jamais le client."""
        client = FakeMCPServerClient()
        with SandboxRunner(make_config(), mcp_client=client) as box:
            box.connect_mcp(stdio="python mcp_tools_mbpp.py")
            probe = box.execute(
                "print(type(read_file).__name__)\n"
                "print([n for n in dir() if 'mcp' in n.lower()])"
            )
            leak = box.execute("import mcp")

        assert probe.success
        assert "function" in probe.stdout
        assert "[]" in probe.stdout
        assert not leak.success

    def test_network_stays_closed_despite_mcp(self) -> None:
        """Brancher MCP ne rouvre pas le reseau du domaine restreint."""
        client = FakeMCPServerClient()
        with SandboxRunner(make_config(), mcp_client=client) as box:
            box.connect_mcp(http="http://127.0.0.1:8000/mcp")
            result = box.execute("import socket")
        assert not result.success

    def test_tool_escapes_the_sandbox_timeout(self) -> None:
        """Un outil plus lent que le timeout aboutit quand meme."""
        client = FakeMCPServerClient(slow_seconds=2.0)
        with SandboxRunner(make_config(timeout=1), mcp_client=client) as box:
            box.connect_mcp(stdio="python mcp_tools_swebench.py")
            result = box.execute("print(run_tests())")
        assert result.success
        assert "3 passed" in result.stdout

    def test_sandbox_timeout_still_applies_to_python_code(self) -> None:
        """Le timeout reste actif pour le code Python du modele."""
        client = FakeMCPServerClient()
        with SandboxRunner(make_config(timeout=2), mcp_client=client) as box:
            box.connect_mcp(stdio="python mcp_tools_mbpp.py")
            result = box.execute("while True:\n    pass")
        assert not result.success and result.timed_out

    def test_tool_failure_becomes_an_observation(self) -> None:
        """Un outil qui echoue ne tue ni le worker ni la boucle."""
        client = FakeMCPServerClient(
            tools=[{"name": "boom", "description": "Always fails"}]
        )
        with SandboxRunner(make_config(), mcp_client=client) as box:
            box.connect_mcp(stdio="python mcp_tools_mbpp.py")
            result = box.execute("boom()")
            assert not result.success
            assert "tool exploded" in (result.error or "")
            assert box.execute("print('alive')").success


class TestDynamicManual:
    """Le manuel se deduit des schemas du serveur connecte."""

    def test_manual_reflects_the_connected_server(self) -> None:
        """Noms, descriptions et types proviennent de list_tools."""
        client = FakeMCPServerClient()
        with SandboxRunner(make_config(), mcp_client=client) as box:
            box.connect_mcp(stdio="python mcp_tools_swebench.py")
            manual = box.tool_manual()

        assert "read_file(filepath: str, start_line: int = None)" in manual
        assert "Read a file with line numbers." in manual
        assert "`filepath` (str, required)" in manual
        assert "`start_line` (int, optional)" in manual
        assert "run_tests()" in manual

    def test_switching_server_switches_the_manual(self) -> None:
        """Un autre serveur produit automatiquement un autre manuel."""
        mbpp = FakeMCPServerClient(tools=[{
            "name": "run_tests",
            "description": "Run a candidate solution against assertions.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "code": {"type": "string"},
                    "test_list": {"type": "array"},
                },
                "required": ["code", "test_list"],
            },
        }])
        with SandboxRunner(make_config(), mcp_client=mbpp) as box:
            box.connect_mcp(stdio="python mcp_tools_mbpp.py")
            manual = box.tool_manual()

        assert "run_tests(code: str, test_list: list)" in manual
        assert "read_file" not in manual

    def test_manual_without_server_is_explicit(self) -> None:
        """Sans serveur, le manuel le dit clairement au modele."""
        with SandboxRunner(make_config()) as box:
            assert "No MCP server is connected" in box.tool_manual()

    def test_unknown_server_shape_is_tolerated(self) -> None:
        """Un outil sans schema reste exposable et documente."""
        tool = MCPToolDefinition.from_any(
            {"name": "mystery", "description": "Unknown server tool"}
        )
        assert tool.signature() == "mystery()"
        assert "mystery()" in build_tool_manual([tool])


class TestAsyncContext:
    """Pas d'interblocage quand la boucle agentique tourne deja."""

    def test_tool_call_from_a_running_event_loop(self) -> None:
        """La sandbox appelee depuis to_thread sert bien les outils.

        C'est la configuration reelle de la boucle agentique : un client
        MCP asynchrone, appele depuis un thread de travail pendant que la
        boucle asyncio de l'agent tourne.
        """
        client = FakeMCPServerClient(slow_seconds=0.2)

        async def scenario() -> Any:
            """Imiter exactement ce que fait ``AgentLoop.run``."""
            with SandboxRunner(make_config(), mcp_client=client) as box:
                box.connect_mcp(stdio="python mcp_tools_swebench.py")
                return await asyncio.to_thread(
                    box.execute, "print(read_file(filepath='/testbed/b.py'))"
                )

        result = asyncio.run(asyncio.wait_for(scenario(), timeout=30))

        assert result.success
        assert "read_file:[('filepath', '/testbed/b.py')]" in result.stdout
        assert result.tool_calls == 1
