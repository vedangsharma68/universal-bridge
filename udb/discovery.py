"""Advertise and browse desktop bridges on the selected IPv4 interface."""

import logging
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

import ifaddr
from zeroconf import IPVersion, ServiceBrowser, ServiceInfo, Zeroconf

SERVICE_TYPE = "_udb._tcp.local."
RECORD_TTL = 30
MAX_PEERS = 32
# Cover Zeroconf's ~19-minute minimum PTR cache lifetime on a missed goodbye.
RETRY_WINDOW = 20 * 60
INSTANCE = re.compile(r"([0-9a-f]{32})\." + re.escape(SERVICE_TYPE), re.IGNORECASE | re.ASCII)
log = logging.getLogger(__name__)


@dataclass
class _Service:
    peer: dict | None
    retry_until: float = 0


def _interface_network(address: str) -> IPv4Network | None:
    for adapter in ifaddr.get_adapters():
        for ip in adapter.ips:
            if ip.ip == address and 0 < ip.network_prefix <= 32:
                return IPv4Network((address, ip.network_prefix), strict=False)
    return None


class Discovery:
    def __init__(self, address: str, port: int):
        self.address = address
        self.port = port
        self.instance_id = uuid4().hex
        self._network = None
        self._status = "unavailable"
        self._services: dict[str, _Service] = {}
        self._lock = Lock()
        self._stop = Event()
        self._zc: Zeroconf | None = None
        self._browser: ServiceBrowser | None = None
        self._worker: Thread | None = None
        try:
            if IPv4Address(address).is_loopback:
                self._status = "disabled"
            else:
                self._network = _interface_network(address)
        except (ValueError, OSError) as exc:
            log.warning("Could not inspect the discovery interface: %s", exc)

    def allows_peer(self, address: str) -> bool:
        try:
            ip = IPv4Address(address)
        except ValueError:
            return False
        network = self._network
        return (
            network is not None and ip in network
            and ip.packed[0] != 0 and not ip.is_loopback and not ip.is_multicast and not ip.is_reserved
            and (network.prefixlen >= 31 or ip not in (network.network_address, network.broadcast_address))
        )

    def start(self) -> None:
        if self._zc is not None or not self.allows_peer(self.address):
            return
        try:
            name = socket.gethostname().split(".", 1)[0].strip()[:60]
            info = ServiceInfo(
                SERVICE_TYPE, f"{self.instance_id}.{SERVICE_TYPE}",
                server=f"udb-{self.instance_id}.local.",
                addresses=[IPv4Address(self.address).packed], port=self.port,
                properties={"v": "1", "name": name if name.isprintable() and name else "Desktop"},
                host_ttl=RECORD_TTL, other_ttl=RECORD_TTL,
            )
            self._stop.clear()
            self._zc = Zeroconf(interfaces=[self.address], ip_version=IPVersion.V4Only)
            self._zc.register_service(info)
            self._browser = ServiceBrowser(self._zc, SERVICE_TYPE, listener=self)
            self._worker = Thread(target=self._refresh, name="udb-discovery-refresh", daemon=True)
            self._worker.start()
            with self._lock:
                self._status = "active"
        except Exception as exc:
            log.warning("Local device discovery could not start: %s", exc)
            self.close()

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            zc, self._zc = self._zc, None
            if self._status != "disabled":
                self._status = "unavailable"
            self._services.clear()
        if self._worker and self._worker.is_alive():
            self._worker.join()
        self._worker = None
        try:
            if self._browser:
                self._browser.cancel()
        except Exception as exc:
            log.warning("Could not stop the discovery browser: %s", exc)
        self._browser = None
        try:
            if zc:
                # Zeroconf sends goodbye records for its registered services.
                zc.close()
        except Exception as exc:
            log.warning("Could not close multicast discovery: %s", exc)

    def snapshot(self) -> dict:
        with self._lock:
            peers = [s.peer.copy() for s in self._services.values() if s.peer is not None]
            peers.sort(key=lambda p: (p["name"].casefold(), p["id"]))
            return {"status": self._status, "peers": peers}

    def _refresh(self) -> None:
        # Zeroconf extends PTR TTLs. Recheck the shorter-lived SRV, TXT and
        # address records too, so a lost goodbye cannot leave a stale desktop.
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="udb-mdns") as pool:
            while not self._stop.wait(RECORD_TTL + 1):
                with self._lock:
                    ids, zc = list(self._services), self._zc
                if zc is None:
                    return
                jobs = [pool.submit(self._resolve, zc, key, refresh=True) for key in ids]
                for job in jobs:
                    job.result()

    def add_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        match = INSTANCE.fullmatch(name)
        if type_.lower() == SERVICE_TYPE and match:
            self._resolve(zc, match[1].lower())

    update_service = add_service

    def remove_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        match = INSTANCE.fullmatch(name)
        if type_.lower() == SERVICE_TYPE and match:
            with self._lock:
                if zc is self._zc:
                    self._services.pop(match[1].lower(), None)

    def _resolve(self, zc: Zeroconf, peer_id: str, *, refresh: bool = False) -> None:
        with self._lock:
            previous = self._services.get(peer_id)
            if zc is not self._zc or peer_id == self.instance_id:
                return
            full = len(self._services) >= MAX_PEERS and all(s.peer for s in self._services.values())
            if previous is None and (refresh or full):
                return
        info = None
        try:
            info = zc.get_service_info(SERVICE_TYPE, f"{peer_id}.{SERVICE_TYPE}", timeout=1000)
            peer = self._read_peer(peer_id, info)
        except Exception as exc:
            log.debug("Could not resolve bridge %s: %s", peer_id, exc)
            peer = None
        with self._lock:
            # A refresh and a browse event may race with each other or shutdown.
            if zc is not self._zc or self._services.get(peer_id) is not previous:
                return
            if peer is None:
                if info is None and (previous or len(self._services) < MAX_PEERS):
                    if previous is None or previous.peer is not None:
                        self._services[peer_id] = _Service(None, monotonic() + RETRY_WINDOW)
                    elif monotonic() >= previous.retry_until:
                        self._services.pop(peer_id)
                else:
                    self._services.pop(peer_id, None)
                return
            for key, service in list(self._services.items()):
                other = service.peer
                if other and (other["address"], other["port"]) == (peer["address"], peer["port"]):
                    del self._services[key]
            if previous is None and len(self._services) >= MAX_PEERS:
                offline = next((key for key, s in self._services.items() if s.peer is None), None)
                if offline is None:
                    return
                del self._services[offline]
            self._services[peer_id] = _Service(peer)

    def _read_peer(self, peer_id: str, info: ServiceInfo | None) -> dict | None:
        if info is None or info.properties.get(b"v") != b"1":
            return None
        name_bytes = info.properties.get(b"name")
        if not name_bytes or not isinstance(name_bytes, bytes):
            return None
        try:
            name = name_bytes.decode("utf-8").strip()
        except UnicodeDecodeError:
            return None
        if not name or not name.isprintable() or len(name) > 60:
            return None
        port = info.port
        if type(port) is not int or not 1 <= port <= 65535:
            return None
        for address in info.parsed_addresses(IPVersion.V4Only):
            if self.allows_peer(address) and (address, port) != (self.address, self.port):
                return {"id": peer_id, "name": name, "address": address, "port": port}
        return None
