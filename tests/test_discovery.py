"""Exercise DNS-SD discovery without depending on the test machine's Wi-Fi."""

from ipaddress import IPv4Address, IPv4Network
from types import SimpleNamespace

import pytest
from zeroconf import IPVersion, ServiceInfo

from udb import discovery

LOCAL = "192.168.44.130"
PEER = "192.168.44.171"
PORT = 8765
INSTANCE = "9" * 32
TYPE = discovery.SERVICE_TYPE


def record(peer_id=INSTANCE, address=PEER, port=PORT, name=b"My Laptop", version=b"1"):
    return ServiceInfo(
        TYPE, f"{peer_id}.{TYPE}", addresses=[IPv4Address(address).packed], port=port,
        properties={b"name": name, b"v": version}, server=f"udb-{peer_id}.local.",
    )


class FakeZeroconf:
    def __init__(self, **kwargs):
        self.options = kwargs
        self.registered = None
        self.answer = None
        self.closed = False
        self.lookups = 0

    def register_service(self, info):
        self.registered = info

    def get_service_info(self, service_type, name, timeout):
        assert service_type == TYPE
        self.lookups += 1
        return self.answer

    def close(self):
        self.closed = True


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.setattr(discovery, "_interface_network", lambda _: IPv4Network("192.168.44.128/26"))
    monkeypatch.setattr(discovery, "Zeroconf", FakeZeroconf)
    monkeypatch.setattr(discovery, "ServiceBrowser", lambda *args, **kwargs: SimpleNamespace(cancel=lambda: None))
    bridge = discovery.Discovery(LOCAL, PORT)
    bridge.start()
    yield bridge
    bridge.close()


def test_service_registration_and_lifecycle(bridge):
    zc = bridge._zc
    assert zc.options == {"interfaces": [LOCAL], "ip_version": IPVersion.V4Only}
    info = zc.registered
    assert info.name == f"{bridge.instance_id}.{TYPE}"
    assert info.parsed_addresses() == [LOCAL]
    assert info.port == PORT
    assert set(info.properties) == {b"v", b"name"}
    assert info.host_ttl == info.other_ttl == discovery.RECORD_TTL
    assert bridge.snapshot() == {"status": "active", "peers": []}

    zc.answer = record()
    bridge.add_service(zc, TYPE, zc.answer.name)
    expected = {"id": INSTANCE, "name": "My Laptop", "address": PEER, "port": PORT}
    assert bridge.snapshot()["peers"] == [expected]
    bridge.snapshot()["peers"][0]["name"] = "Changed"
    assert bridge.snapshot()["peers"] == [expected]
    bridge.close()
    bridge.add_service(zc, TYPE, f"{INSTANCE}.{TYPE}")
    assert zc.closed and bridge.snapshot()["peers"] == []


def test_peer_updates_restart_duplicates_and_goodbye(bridge):
    zc = bridge._zc
    zc.answer = record()
    bridge.add_service(zc, TYPE, zc.answer.name)
    zc.answer = record(name=b"Office PC")
    bridge.update_service(zc, TYPE, zc.answer.name.upper())
    assert [peer["name"] for peer in bridge.snapshot()["peers"]] == ["Office PC"]

    restarted = "a" * 32
    zc.answer = record(restarted)
    bridge.add_service(zc, TYPE, zc.answer.name)
    bridge.remove_service(zc, TYPE, f"{INSTANCE}.{TYPE}")
    assert [peer["id"] for peer in bridge.snapshot()["peers"]] == [restarted]
    bridge.remove_service(zc, TYPE, zc.answer.name)
    assert not bridge.snapshot()["peers"]


def test_offline_peer_can_return_with_same_id_and_eventually_expires(bridge, monkeypatch):
    now = 100
    monkeypatch.setattr(discovery, "monotonic", lambda: now)
    zc = bridge._zc
    zc.answer = record()
    bridge.add_service(zc, TYPE, zc.answer.name)
    zc.answer = None
    bridge._resolve(zc, INSTANCE, refresh=True)
    assert not bridge.snapshot()["peers"]
    zc.answer = record()
    bridge._resolve(zc, INSTANCE, refresh=True)
    assert [peer["id"] for peer in bridge.snapshot()["peers"]] == [INSTANCE]
    zc.answer = None
    bridge._resolve(zc, INSTANCE, refresh=True)
    now += discovery.RETRY_WINDOW + 1
    bridge._resolve(zc, INSTANCE, refresh=True)
    assert not bridge._services


def test_goodbye_during_resolution(bridge, monkeypatch):
    zc = bridge._zc
    answer = record()

    def resolve(service_type, name, timeout):
        bridge.remove_service(zc, service_type, name)
        return answer

    monkeypatch.setattr(zc, "get_service_info", resolve)
    bridge.add_service(zc, TYPE, answer.name)
    assert not bridge.snapshot()["peers"]


@pytest.mark.parametrize("address", [
    "localhost", "::1", "127.0.0.1", "0.0.0.0", "255.255.255.255", "224.0.0.251",
    "192.168.44.20", "192.168.44.128", "192.168.44.191", "192.168.99.4", "8.8.8.8",
])
def test_actual_subnet_boundary(bridge, address):
    assert not bridge.allows_peer(address)
    assert bridge.allows_peer(PEER)


@pytest.mark.parametrize("fields", [
    {"name": b""}, {"name": b"a\x00b"}, {"name": b"\xff"}, {"name": b"a" * 61},
    {"version": b"2"}, {"port": 0}, {"address": LOCAL}, {"address": "10.0.0.12"},
])
def test_malformed_incompatible_and_local_endpoints(bridge, fields):
    zc = bridge._zc
    zc.answer = record(**fields)
    bridge.add_service(zc, TYPE, zc.answer.name)
    assert not bridge.snapshot()["peers"]


def test_self_filter_and_capacity(bridge, monkeypatch):
    monkeypatch.setattr(discovery, "MAX_PEERS", 1)
    zc = bridge._zc
    bridge.add_service(zc, TYPE, f"{bridge.instance_id}.{TYPE}")
    bridge.add_service(zc, TYPE, f"invalid.{TYPE}")
    assert zc.lookups == 0
    zc.answer = record()
    bridge.add_service(zc, TYPE, zc.answer.name)
    zc.answer = record("b" * 32, port=8766)
    bridge.add_service(zc, TYPE, zc.answer.name)
    assert len(bridge.snapshot()["peers"]) == zc.lookups == 1


def test_disabled_or_unavailable(monkeypatch):
    loopback = discovery.Discovery("127.0.0.1", PORT)
    loopback.start()
    loopback.close()
    assert loopback.snapshot() == {"status": "disabled", "peers": []}

    monkeypatch.setattr(discovery, "_interface_network", lambda _: IPv4Network("192.168.44.128/26"))
    bridge = discovery.Discovery(LOCAL, PORT)
    zc = FakeZeroconf()
    monkeypatch.setattr(discovery, "Zeroconf", lambda **kwargs: zc)

    def fail_register(info):
        raise OSError("multicast unavailable")

    monkeypatch.setattr(zc, "register_service", fail_register)
    bridge.start()
    assert zc.closed and bridge.snapshot() == {"status": "unavailable", "peers": []}
    assert bridge.allows_peer(PEER)
