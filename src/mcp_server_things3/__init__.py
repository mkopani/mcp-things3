"""
MCP Server for Things3 integration.
"""

from .server import server

__version__ = "0.1.0"

def main():
    """Console-script entry point."""
    import asyncio
    from .server import main as _main

    asyncio.run(_main())
