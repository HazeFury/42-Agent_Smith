"""Contrat du client MCP et manuel d'outils genere dynamiquement.

Le sujet place le client MCP *dans* la sandbox : c'est elle qui se connecte
au serveur, decouvre les outils et les expose comme fonctions Python. Ce
module definit donc :

- ``MCPToolDefinition`` : la forme normalisee d'un outil decouvert ;
- ``MCPClient`` : le contrat asynchrone minimal attendu d'un client, pour
  que ``SandboxRunner`` n'ait aucune dependance envers une implementation
  particuliere (et que les tests puissent fournir une doublure) ;
- ``build_tool_manual`` : la generation du manuel injecte dans le prompt, a
  partir des seuls schemas du serveur connecte. Changer de serveur change
  donc le manuel, sans toucher au code.

Rappel de la frontiere : le client vit dans le processus parent, aux cotes
du worker et non dedans. Le placer dans le domaine restreint obligerait a y
rouvrir le reseau pour le transport HTTP, ce qui contredirait frontalement
l'interdiction d'acces reseau.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Protocol, runtime_checkable

from pydantic import BaseModel, Field

#: Types JSON Schema traduits en annotations Python lisibles.
_JSON_TYPE_TO_PYTHON: Dict[str, str] = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
    "array": "list",
    "object": "dict",
    "null": "None",
}


class MCPToolDefinition(BaseModel):
    """Outil expose par un serveur MCP."""

    name: str = Field(..., description="Nom appelable de l'outil")
    description: str = Field(
        default="", description="Description fournie par le serveur"
    )
    parameters: Dict[str, Any] = Field(
        default_factory=dict,
        description="JSON Schema des parametres (champ inputSchema du MCP)",
    )

    @classmethod
    def from_any(cls, tool: Any) -> "MCPToolDefinition":
        """Normaliser un outil, quel que soit le client utilise.

        Accepte aussi bien un dictionnaire qu'un objet du SDK officiel
        (attributs ``name``, ``description``, ``inputSchema``).
        """
        if isinstance(tool, MCPToolDefinition):
            return tool
        if isinstance(tool, dict):
            return cls(
                name=str(tool.get("name", "")),
                description=str(tool.get("description") or ""),
                parameters=dict(
                    tool.get("inputSchema") or tool.get("parameters") or {}
                ),
            )
        return cls(
            name=str(getattr(tool, "name", "")),
            description=str(getattr(tool, "description", "") or ""),
            parameters=dict(
                getattr(tool, "inputSchema", None)
                or getattr(tool, "parameters", None)
                or {}
            ),
        )

    def signature(self) -> str:
        """Rendre une signature Python lisible a partir du JSON Schema."""
        properties = self.parameters.get("properties")
        if not isinstance(properties, dict) or not properties:
            return f"{self.name}()"

        required = self.parameters.get("required")
        required_names = set(required) if isinstance(required, list) else set()

        rendered: List[str] = []
        for parameter_name, schema in properties.items():
            annotation = self._python_type(schema)
            if parameter_name in required_names:
                rendered.append(f"{parameter_name}: {annotation}")
            else:
                rendered.append(f"{parameter_name}: {annotation} = None")
        return f"{self.name}({', '.join(rendered)})"

    @staticmethod
    def _python_type(schema: Any) -> str:
        """Traduire un type JSON Schema en annotation Python."""
        if not isinstance(schema, dict):
            return "Any"
        declared = schema.get("type")
        if isinstance(declared, list):
            parts = [
                _JSON_TYPE_TO_PYTHON.get(str(item), "Any")
                for item in declared
            ]
            return " | ".join(dict.fromkeys(parts))
        return _JSON_TYPE_TO_PYTHON.get(str(declared), "Any")

    def to_spec(self) -> Dict[str, Any]:
        """Projeter l'outil en JSON simple pour le worker."""
        return {
            "name": self.name,
            "description": self.description,
            "signature": self.signature(),
        }


@runtime_checkable
class MCPClient(Protocol):
    """Contrat asynchrone minimal d'un client MCP.

    Les deux transports imposes par le sujet sont representes : stdio et
    streamable HTTP.
    """

    async def connect_stdio(self, command: str) -> None:
        """Ouvrir une session via un serveur lance en sous-processus."""
        ...

    async def connect_http(self, url: str) -> None:
        """Ouvrir une session via streamable HTTP."""
        ...

    async def list_tools(self) -> Iterable[Any]:
        """Lister les outils exposes par le serveur connecte."""
        ...

    async def call_tool(self, name: str, arguments: Dict[str, Any]) -> Any:
        """Executer un outil et retourner son resultat."""
        ...

    async def close(self) -> None:
        """Fermer la session et liberer le transport."""
        ...


_MANUAL_HEADER = """\
## Tools

The following functions come from the connected MCP server. They run
outside the sandbox, so they are not limited by its imports, paths or
execution timeout. Call them like regular Python functions, with keyword
arguments only, and print what you want to read.
"""

_NO_TOOLS = """\
## Tools

No MCP server is connected: only plain Python and `final_answer` are
available in this sandbox.
"""


def build_tool_manual(tools: Iterable[MCPToolDefinition]) -> str:
    """Composer le manuel d'outils injecte dans le prompt systeme.

    Le manuel est deduit uniquement des schemas remontes par le serveur :
    brancher un autre serveur MCP change le manuel sans modifier le code.

    Args:
        tools: Outils decouverts via ``list_tools``.

    Returns:
        Un manuel Markdown, ou un message explicite s'il n'y a aucun outil.
    """
    tool_list = list(tools)
    if not tool_list:
        return _NO_TOOLS

    sections: List[str] = [_MANUAL_HEADER]
    for tool in tool_list:
        lines = [f"### `{tool.signature()}`"]
        if tool.description:
            lines.append(tool.description.strip())
        lines.extend(_render_parameters(tool))
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def _render_parameters(tool: MCPToolDefinition) -> List[str]:
    """Detailler les parametres d'un outil, types et obligations compris."""
    properties = tool.parameters.get("properties")
    if not isinstance(properties, dict) or not properties:
        return []

    required = tool.parameters.get("required")
    required_names = set(required) if isinstance(required, list) else set()

    lines: List[str] = []
    for parameter_name, schema in properties.items():
        annotation = MCPToolDefinition._python_type(schema)
        status = "required" if parameter_name in required_names else "optional"
        detail = ""
        if isinstance(schema, dict) and schema.get("description"):
            detail = f" — {str(schema['description']).strip()}"
        lines.append(
            f"- `{parameter_name}` ({annotation}, {status}){detail}"
        )
    return lines
