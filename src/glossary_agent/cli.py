from __future__ import annotations
import logging
import os
from pathlib import Path

import click


@click.command()
@click.option(
    "--repo",
    default=".",
    show_default=True,
    envvar="ONTOCHAT_REPO",
    help="Path to the glossary repository directory.",
)
@click.option(
    "--transport",
    default="stdio",
    show_default=True,
    type=click.Choice(["stdio", "sse"]),
    help="MCP transport (stdio for Claude Code; sse for HTTP clients).",
)
@click.option("--host", default="127.0.0.1", show_default=True, help="Host for SSE transport.")
@click.option("--port", default=8000, show_default=True, help="Port for SSE transport.")
@click.option("--verbose", is_flag=True, help="Enable verbose logging.")
def main(repo: str, transport: str, host: str, port: int, verbose: bool) -> None:
    """glossary-agent — Conversational Glossary Manager MCP Server.

    Start the MCP server pointing at a local glossary directory.
    Wire it into Claude Code via .claude/settings.json (see README).

    Example:
        glossary-agent --repo ./my-glossary
    """
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    from .server import mcp, init_server

    repo_path = Path(repo).resolve()
    if not repo_path.exists():
        repo_path.mkdir(parents=True)
        click.echo(f"Created glossary repository at {repo_path}", err=True)

    os.environ["ONTOCHAT_REPO"] = str(repo_path)
    init_server(repo_path)

    if transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport="sse", host=host, port=port)
