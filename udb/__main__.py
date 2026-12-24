import argparse
from tempfile import TemporaryDirectory

import uvicorn

from .app import create_app
from .discovery import Discovery
from .network import lan_address, validate_address


def main() -> None:
    parser = argparse.ArgumentParser(description="Receive files from a browser on your Wi-Fi.")
    parser.add_argument("--host-ip", help="Override automatic detection with the desktop Wi-Fi IPv4 address.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-discovery", action="store_true", help="Disable nearby discovery and keep QR pairing.")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    try:
        address = validate_address(args.host_ip or lan_address())
    except ValueError as exc:
        parser.error(str(exc))

    with TemporaryDirectory(prefix="udb-") as storage:
        print(f"Desktop controls: http://127.0.0.1:{args.port}", flush=True)
        discovery = None if args.no_discovery else Discovery(address, args.port)
        uvicorn.run(
            create_app(address, args.port, storage, discovery=discovery),
            host="0.0.0.0",
            port=args.port,
            proxy_headers=False,
            ws="websockets-sansio",
            ws_max_size=1024,
        )


if __name__ == "__main__":
    main()
