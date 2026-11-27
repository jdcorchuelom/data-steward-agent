"""Lanzador local: py -m steward_agents [--host 127.0.0.1] [--port 8080].

En Windows uvicorn usa ProactorEventLoop, que psycopg async no soporta (InterfaceError al
escribir en Neon). Aquí se usa SelectorEventLoop. En Linux/Cloud Run el Dockerfile sigue con
el CLI de uvicorn.
"""
from __future__ import annotations

import argparse
import asyncio
import sys

import uvicorn


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    a = ap.parse_args()
    server = uvicorn.Server(uvicorn.Config("steward_agents.app:app_factory", factory=True, host=a.host, port=a.port))
    if sys.platform == "win32":
        asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)
    else:
        server.run()


if __name__ == "__main__":
    main()
