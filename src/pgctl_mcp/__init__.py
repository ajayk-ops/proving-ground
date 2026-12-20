"""Read-only MCP server exposing pgctl's deterministic analysis to MCP clients.

Optional extra: ``pip install 'proving-ground[mcp]'``.  Importing this package never imports the
MCP SDK, so the confinement and tool logic stay testable (and auditable) without it.
"""

__all__ = ["confine", "tools", "server"]
