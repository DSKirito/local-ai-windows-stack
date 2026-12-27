"""Run Google colab-mcp as a Streamable HTTP MCP server on 127.0.0.1:8091/mcp.

colab-mcp (FastMCP 2.14) only starts the stdio transport from its CLI entrypoint,
but FastMCP itself supports streamable-http natively, so this launcher repeats
colab_mcp.main_async() setup and serves it over HTTP instead of stdio.
Goose connects to it as the streamable_http extension colab-mcp.
"""
import asyncio
import logging
import os
import sys

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
os.makedirs(LOG_DIR, exist_ok=True)

from colab_mcp import mcp, init_logger  # noqa: E402
from colab_mcp.session import ColabSessionProxy  # noqa: E402

HOST = os.environ.get("COLAB_MCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("COLAB_MCP_PORT", "8091"))


async def main_async() -> None:
    init_logger(LOG_DIR)
    logging.info("starting colab-mcp streamable-http on %s:%s/mcp", HOST, PORT)
    session_mcp = ColabSessionProxy()
    await session_mcp.start_proxy_server()
    mcp.mount(session_mcp.proxy_server)
    for middleware in session_mcp.middleware:
        mcp.add_middleware(middleware)
    try:
        await mcp.run_async(
            transport="streamable-http",
            host=HOST,
            port=PORT,
            path="/mcp",
            show_banner=False,
        )
    finally:
        await session_mcp.cleanup()


def main() -> None:
    if sys.platform == "win32":
        # Local browser and websocket traffic should not go through a system proxy.
        os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
