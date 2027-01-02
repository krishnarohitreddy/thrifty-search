"""thrifty-search — an MCP server that gives LLMs token-efficient,
trust-gated web and product search.

The engine is the Dec 2026 POC (see the project README): parallel
fan-out search -> fetch/extract -> structured records under a hard
token budget -> a deterministic trust gate for prices -> cache with
per-type TTLs.
"""

__version__ = "0.2.0"
