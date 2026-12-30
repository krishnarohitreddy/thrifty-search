"""
End-to-end smoke test: spawn the thrifty-search server over stdio with
the MCP SDK client, list its tools, then make one live call to each
search tool and print the raw outputs + estimated payload tokens.

Run from the project root, inside the project venv:

    python scripts/test_client.py

Token counts are ESTIMATES (chars / 4), the same convention the POC
uses everywhere — no tokenizer dependency.
"""

import asyncio
import os
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import get_default_environment, stdio_client

WEB_Q = "How tall is the Shanghai Tower in metres?"
PRODUCT_Q = "Sony WH-1000XM5 headphones cheapest price"


def est_tokens(text: str) -> int:
    return max(1, len(text) // 4)


async def main() -> None:
    # Pass the current environment through to the server subprocess.
    # The SDK's default env is a small whitelist that drops the
    # http_proxy/https_proxy variables — on hosts that reach the
    # internet through a proxy,
    # the server would otherwise have no route out and every search
    # would silently return nothing.
    env = {**get_default_environment(), **os.environ}
    params = StdioServerParameters(command=sys.executable,
                                   args=["-m", "thrifty_search"],
                                   env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print("TOOLS:", [t.name for t in tools.tools])
            for name, args in (("web_search", {"query": WEB_Q}),
                               ("product_search", {"query": PRODUCT_Q})):
                t0 = time.time()
                res = await session.call_tool(name, args)
                text = "".join(c.text for c in res.content
                               if c.type == "text")
                dt = time.time() - t0
                print(f"\n===== {name}({args['query']!r}) "
                      f"[{dt:.1f}s wall, payload ~{est_tokens(text)} "
                      f"est. tokens] =====")
                print(text)


if __name__ == "__main__":
    asyncio.run(main())
