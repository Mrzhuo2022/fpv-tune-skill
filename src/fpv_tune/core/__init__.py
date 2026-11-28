"""Pure core logic for fpv-tune.

This package must stay free of IO, framework and transport dependencies:
no file/network access, no ``mcp``/``typer`` imports. Inputs and outputs are
dataclasses / plain dicts so the MCP server and the CLI can share everything.
"""
