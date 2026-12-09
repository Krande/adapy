import argparse
import asyncio
import pathlib

from ada.comms.wsock.server import WebSocketAsyncServer
from ada.config import logger

WS_ASYNC_SERVER_PY = pathlib.Path(__file__)


async def start_async_server(host="localhost", port=8765, debug_mode=False, log_level="DEBUG", origins=()):
    logger.setLevel(log_level)
    is_debug = False
    if log_level == "DEBUG":
        is_debug = True

    server = WebSocketAsyncServer(host, port, debug=is_debug, origins=origins)
    await server.start_async()


def ws_async_cli_app():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    # Origins allowed on top of the server's defaults (this machine, files on disk, VS Code), ';'-separated.
    parser.add_argument("--origins", type=str, default="localhost")
    parser.add_argument("--host", type=str, default="localhost")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--open-viewer", action="store_true")
    parser.add_argument("--log-level", type=str, default="DEBUG")
    args = parser.parse_args()

    # "localhost" is the default: what the server allows anyway (any port on this machine).
    origins_list = [o for o in args.origins.split(";") if o and o != "localhost"]

    if args.open_viewer:
        from ada.visit.rendering.renderer_react import RendererReact

        RendererReact().show()

    asyncio.run(start_async_server(args.host, args.port, log_level=args.log_level, origins=origins_list))


if __name__ == "__main__":
    ws_async_cli_app()
