"""Stdio MCP server exposing the theory tools. Run: ``python3 -m socionics_agent.knowledge.mcp_server``.

mcp 2.3 API used (this is NOT the 1.x ``FastMCP``):
- server: ``from mcp.server.mcpserver import MCPServer``; ``@server.tool()``; ``server.run("stdio")``
- tool errors: ``from mcp.server.mcpserver.exceptions import ToolError`` (becomes ``isError`` result)
- client (tests): ``from mcp import Client, StdioServerParameters``;
  ``async with Client(StdioServerParameters(...)) as c``: ``c.list_tools()``, ``c.call_tool(name, args)``

Read-only, stdio only, no network I/O. ``mcp`` is imported only in this module.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import tools
from .corpus import get_corpus

__all__ = ["build_server", "main"]


def _unwrap(result: dict[str, Any]) -> dict[str, Any]:
    if "error" in result:
        raise ToolError(result["error"])
    return result


def build_server() -> MCPServer:
    """Create the stdio MCP server exposing the theory tools; each tool is a thin wrapper over ``tools``."""
    server = MCPServer("socionics-theory")

    @server.tool()
    def search_theory(query: str, k: int = 5) -> dict[str, Any]:
        """Search the project's Socionics theory passages (BM25, Chinese and English terms). Returns up to k (1-10) passages, each with a stable id, title, text and score."""
        return _unwrap(tools.search_theory(query, k))

    @server.tool()
    def get_element(element: str) -> dict[str, Any]:
        """Get the theory passages for one information element: one of Ti, Te, Fi, Fe, Ni, Ne, Si, Se."""
        return _unwrap(tools.get_element(element))

    @server.tool()
    def get_model_a_position(position: str) -> dict[str, Any]:
        """Get the Model A position passage: one of leading, creative, role, vulnerable, suggestive, mobilising, ignoring, demonstrative."""
        return _unwrap(tools.get_model_a_position(position))

    @server.tool()
    def get_type_profile(type: str) -> dict[str, Any]:
        """Get a Socionics type profile (display name, description, quadra, Model A function stack) by three-letter code, e.g. EIE."""
        return _unwrap(tools.get_type_profile(type))

    @server.tool()
    def probe_intents(element: str | None = None, contrast: str | None = None, limit: int = 5) -> dict[str, Any]:
        """List what probe-bank items want to learn (element, contrast key like 'Ne:vulnerable_vs_suggestive', and the observable markers each one looks for). Filter by element and/or contrast. Returns intents only, never question wording."""
        return _unwrap(tools.probe_intents(element, contrast, limit))

    return server


def main() -> None:
    """Entry point: build the corpus eagerly, then serve the theory tools over stdio."""
    get_corpus()  # build eagerly so corpus errors surface at start-up
    build_server().run("stdio")


if __name__ == "__main__":
    main()
