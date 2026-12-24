"""IPv4 address selection and local QR encoding."""

import ipaddress
import socket

import qrcode
from qrcode.image.svg import SvgPathImage


def lan_address() -> str:
    # UDP connect selects a route without sending a packet.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("192.0.2.1", 9))
            return sock.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def validate_address(address: str) -> str:
    ip = ipaddress.IPv4Address(address)
    if ip.is_unspecified or ip.is_multicast:
        raise ValueError("Specify the desktop's Wi-Fi IPv4 address.")
    return str(ip)


def connection_qr(url: str) -> bytes:
    return qrcode.make(url, image_factory=SvgPathImage).to_string()
