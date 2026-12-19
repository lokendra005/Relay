"""Start Relay: the console/API on 127.0.0.1:8000 and the MCP server on 127.0.0.1:8400, sharing one runtime.

    RELAY_DATA_DIR=./demo-data python serve.py

Both bind to localhost only. Ports: RELAY_API_PORT (8000), RELAY_MCP_PORT (8400).
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import uvicorn

from tools import Relay


async def main() -> None:
    data = Path(os.environ.get("RELAY_DATA_DIR", Path(__file__).parent / "data"))
    data.mkdir(parents=True, exist_ok=True)
    api_port = int(os.environ.get("RELAY_API_PORT", 8000))
    mcp_port = int(os.environ.get("RELAY_MCP_PORT", 8400))
    os.environ.setdefault("RELAY_MCP_URL", f"http://127.0.0.1:{mcp_port}/mcp")
    import api
    import mcp_server
    relay = Relay(str(data / "relay.db"), str(data / "dest.db"))
    servers = [uvicorn.Server(uvicorn.Config(api.create_app(relay=relay), host="127.0.0.1", port=api_port, log_level="warning")),
               uvicorn.Server(uvicorn.Config(mcp_server.build_app(relay), host="127.0.0.1", port=mcp_port, log_level="warning"))]
    print(f"Relay console  http://127.0.0.1:{api_port}   ·   Agent Studio  http://127.0.0.1:{api_port}/studio")
    print(f"Relay MCP      http://127.0.0.1:{mcp_port}/mcp   (Streamable HTTP)   ·   data {data}")
    await asyncio.gather(*(s.serve() for s in servers))


if __name__ == "__main__":
    asyncio.run(main())
