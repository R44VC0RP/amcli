"""BLE Mesh proxy client — network layer PDU construction/parsing and the
bleak-based connection to an amaran light's Mesh Proxy GATT service.

Protocol ported from the verified TypeScript implementation in
wesbos/amaran-BLE-control (src/mesh-controller.ts).

Key facts learned from that project:
  - All physical controls use the Telink proprietary opcode 0x26. Standard
    BLE Mesh models respond but are decoupled from the physical LED output.
  - The Telink proxy requires a handshake before it forwards PDUs:
    Set Filter Type (whitelist) -> wait Filter Status -> Add Addresses.
"""

import asyncio
import logging
import random
import time

from .crypto import k2, k4, s1, aes_cmac, aes_ecb_block, aes_ccm_encrypt, aes_ccm_decrypt
from . import telink

log = logging.getLogger("amaran.mesh")

# Provisioner address (0x0001 is standard for SIG mesh provisioner).
LOCAL_ADDRESS = 0x0001
DEFAULT_TTL = 10
GROUP_ALL = 0xC000

# BLE UUIDs
PROXY_SERVICE = "00001828-0000-1000-8000-00805f9b34fb"
PROXY_DATA_IN = "00002add-0000-1000-8000-00805f9b34fb"  # write mesh messages here
PROXY_DATA_OUT = "00002ade-0000-1000-8000-00805f9b34fb"  # notifications come from here

# Proxy PDU types
PROXY_TYPE_NETWORK = 0x00
PROXY_TYPE_BEACON = 0x01
PROXY_TYPE_PROXY_CONFIG = 0x02

# Proxy configuration opcodes (BLE Mesh spec §6.5)
PROXY_CFG_SET_FILTER_TYPE = 0x00
PROXY_CFG_ADD_ADDRESSES = 0x01
PROXY_FILTER_WHITELIST = 0x00


class MeshError(Exception):
    pass


# ─── Nonces ──────────────────────────────────────────────────────────────────


def app_nonce(seq: int, src: int, dst: int, iv_index: int) -> bytes:
    return (
        bytes([0x01, 0x00])
        + seq.to_bytes(3, "big")
        + src.to_bytes(2, "big")
        + dst.to_bytes(2, "big")
        + iv_index.to_bytes(4, "big")
    )


def net_nonce(ctl: int, ttl: int, seq: int, src: int, iv_index: int) -> bytes:
    return (
        bytes([0x00, (ctl << 7) | (ttl & 0x7F)])
        + seq.to_bytes(3, "big")
        + src.to_bytes(2, "big")
        + b"\x00\x00"
        + iv_index.to_bytes(4, "big")
    )


def proxy_nonce(seq: int, src: int, iv_index: int) -> bytes:
    return (
        bytes([0x03, 0x00])
        + seq.to_bytes(3, "big")
        + src.to_bytes(2, "big")
        + b"\x00\x00"
        + iv_index.to_bytes(4, "big")
    )


def compute_pecb(priv_key: bytes, iv_index: int, privacy_random7: bytes) -> bytes:
    """PECB for network header obfuscation."""
    block = bytes(5) + iv_index.to_bytes(4, "big") + privacy_random7
    assert len(block) == 16
    return aes_ecb_block(priv_key, block)


# ─── Outbound PDU construction ───────────────────────────────────────────────


def _opcode_bytes(op: int) -> bytes:
    first = op & 0xFF
    if first < 0x80:
        return bytes([first])
    if first < 0xC0:
        return bytes([first, (op >> 8) & 0xFF])
    return bytes([first, (op >> 8) & 0xFF, (op >> 16) & 0xFF])


def build_proxy_pdu(
    app_key: bytes,
    aid: int,
    nid: int,
    enc_key: bytes,
    priv_key: bytes,
    seq: int,
    src: int,
    dst: int,
    iv_index: int,
    opcode: int,
    params: bytes,
    ttl: int = DEFAULT_TTL,
) -> bytes:
    """Build the full proxy PDU for a mesh access message (app-key encrypted)."""
    # 1. Access PDU = opcode + params
    access_pdu = _opcode_bytes(opcode) + params

    # 2. Encrypt access PDU with AppKey -> upper transport PDU
    upper_encrypted = aes_ccm_encrypt(app_key, app_nonce(seq, src, dst, iv_index), access_pdu, 4)

    # 3. Lower transport PDU = [AKF=1 | AID(6 bits)] + upper transport
    lower_transport = bytes([0x40 | (aid & 0x3F)]) + upper_encrypted

    # 4. Encrypt [DST + lowerTransport] with EncKey
    ctl = 0
    net_payload = dst.to_bytes(2, "big") + lower_transport
    encrypted_payload = aes_ccm_encrypt(enc_key, net_nonce(ctl, ttl, seq, src, iv_index), net_payload, 4)

    # 5. Obfuscate network header
    ivi = iv_index & 1
    pecb = compute_pecb(priv_key, iv_index, encrypted_payload[:7])
    hdr = bytes([(ctl << 7) | (ttl & 0x7F)]) + seq.to_bytes(3, "big") + src.to_bytes(2, "big")
    obfuscated = bytes(h ^ p for h, p in zip(hdr, pecb))

    # 6. Network PDU = [IVI|NID] + obfuscated header + encrypted payload
    network_pdu = bytes([(ivi << 7) | (nid & 0x7F)]) + obfuscated + encrypted_payload

    # 7. Proxy PDU = [SAR=0, TYPE=Network] + Network PDU
    return bytes([PROXY_TYPE_NETWORK]) + network_pdu


def build_proxy_config_pdu(
    nid: int,
    enc_key: bytes,
    priv_key: bytes,
    seq: int,
    src: int,
    iv_index: int,
    opcode: int,
    params: bytes,
) -> bytes:
    """Proxy Configuration PDU (BLE Mesh spec §6.5), CTL=1, encrypted with
    EncKey + proxy nonce (type 0x03)."""
    ctl, ttl, dst = 1, 0, 0x0000

    transport_pdu = bytes([opcode & 0x7F]) + params
    net_payload = dst.to_bytes(2, "big") + transport_pdu
    encrypted = aes_ccm_encrypt(enc_key, proxy_nonce(seq, src, iv_index), net_payload, 4)

    ivi = iv_index & 1
    pecb = compute_pecb(priv_key, iv_index, encrypted[:7])
    hdr = bytes([(ctl << 7) | ttl]) + seq.to_bytes(3, "big") + src.to_bytes(2, "big")
    obfuscated = bytes(h ^ p for h, p in zip(hdr, pecb))

    network_pdu = bytes([(ivi << 7) | (nid & 0x7F)]) + obfuscated + encrypted
    return bytes([PROXY_TYPE_PROXY_CONFIG]) + network_pdu


# ─── Inbound PDU parsing ─────────────────────────────────────────────────────


def parse_iv_index_from_proxy(data: bytes) -> int | None:
    """Parse IV index from a Secure Network Beacon proxy PDU."""
    if len(data) < 23:
        return None
    if (data[0] & 0x3F) != PROXY_TYPE_BEACON or data[1] != 0x01:
        return None
    return int.from_bytes(data[11:15], "big")


class InboundMessage:
    def __init__(self, seq: int, src: int, dst: int, access_pdu: bytes):
        self.seq, self.src, self.dst = seq, src, dst
        op = access_pdu[0]
        if op < 0x80:
            self.opcode, self.params = op, access_pdu[1:]
        elif op < 0xC0:
            self.opcode = access_pdu[0] | (access_pdu[1] << 8)
            self.params = access_pdu[2:]
        else:
            self.opcode = access_pdu[0] | (access_pdu[1] << 8) | (access_pdu[2] << 16)
            self.params = access_pdu[3:]


# ─── Controller ──────────────────────────────────────────────────────────────


class MeshController:
    """Connects to one amaran light's Mesh Proxy GATT service and sends
    mesh messages to any address in the network."""

    def __init__(self, net_key_hex: str, app_key_hex: str, src: int = LOCAL_ADDRESS):
        net_key = bytes.fromhex(net_key_hex)
        self.app_key = bytes.fromhex(app_key_hex)
        self.nid, self.enc_key, self.priv_key = k2(net_key)
        self.aid = k4(self.app_key)
        self.network_id = aes_cmac(aes_cmac(s1(b"smk3"), net_key), b"id64\x01")[8:16]
        self._beacon_network_id: bytes | None = None
        self.src = src
        self.iv_index = 0
        # Random start in 12M-16M range: avoids replay rejection between runs.
        self.seq = random.randint(12_000_000, 16_000_000)
        self.client = None
        self.device = None
        self._notify_queue: asyncio.Queue[bytes] = asyncio.Queue()
        self._beacon_event = asyncio.Event()
        self._filter_status_event = asyncio.Event()

    # ── scanning ────────────────────────────────────────────────────────────

    @staticmethod
    async def scan(timeout: float = 6.0) -> list:
        """Return [(BLEDevice, AdvertisementData)] for devices advertising the
        Mesh Proxy service."""
        from bleak import BleakScanner

        found: dict[str, tuple] = {}

        def on_detect(dev, adv):
            found[dev.address] = (dev, adv)

        scanner = BleakScanner(on_detect, service_uuids=[PROXY_SERVICE])
        await scanner.start()
        await asyncio.sleep(timeout)
        await scanner.stop()
        return list(found.values())

    # ── connect / handshake ─────────────────────────────────────────────────

    @staticmethod
    def _adv_mac(adv) -> str | None:
        """Telink lights embed their MAC in manufacturer data (company 0x0211),
        little-endian after a leading flag byte."""
        data = (adv.manufacturer_data or {}).get(0x0211)
        if data and len(data) >= 7:
            mac = ":".join(f"{b:02X}" for b in data[1:7])
            return mac
        return None

    async def connect(self, devices: list, preferred_macs: list[str] | None = None,
                      connect_timeout: float = 10.0) -> str:
        """Try each scanned proxy candidate until the filter handshake
        completes. Candidates whose advertised MAC belongs to our mesh go
        first; the beacon Network ID check rejects foreign proxies."""
        from bleak import BleakClient

        if not devices:
            raise MeshError(
                "No lights found advertising the mesh proxy service. "
                "Check Bluetooth is on and quit the amaran Desktop app."
            )

        preferred = {m.upper() for m in (preferred_macs or [])}

        def rank(item):
            dev, adv = item
            mac = self._adv_mac(adv)
            if mac and mac.upper() in preferred:
                return 0  # one of our lights
            if mac:
                return 2  # some other Telink mesh device (e.g. neighbour's)
            return 1

        last_err: Exception | None = None
        for dev, adv in sorted(devices, key=rank):
            name = adv.local_name or dev.name or dev.address
            log.info("connecting to %s (%s)...", name, dev.address)
            try:
                client = BleakClient(dev, timeout=connect_timeout)
                await client.connect()
                self.client = client  # set before handshake: it writes PDUs
                try:
                    await self._handshake(client)
                except Exception as e:
                    last_err = e
                    self.client = None
                    log.info("handshake failed on %s: %s — trying next", name, e)
                    await client.disconnect()
                    continue
                self.device = dev
                log.info("connected via %s", name)
                return name
            except Exception as e:
                last_err = e
                log.info("connect failed on %s: %s — trying next", name, e)

        raise MeshError(f"Could not establish a mesh proxy connection ({last_err})")

    async def _handshake(self, client) -> None:
        """Mirror of the Telink SDK's normalConnectPeripheral: subscribe to
        Data Out, 500ms pause, Set Filter Type (whitelist), wait for Filter
        Status, then Add Addresses."""
        char_in = client.services.get_characteristic(PROXY_DATA_IN)
        char_out = client.services.get_characteristic(PROXY_DATA_OUT)
        if not char_in or not char_out:
            raise MeshError("mesh proxy characteristics not found")
        self._char_in = char_in
        self._beacon_event.clear()
        self._beacon_network_id = None
        self._filter_status_event.clear()

        await client.start_notify(char_out, self._on_notify)

        # IV index from Secure Network Beacon (usually 0); don't block long.
        # The beacon's Network ID identifies *which* mesh this proxy belongs
        # to — reject neighbours' lights before writing anything.
        try:
            await asyncio.wait_for(self._beacon_event.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            log.info("no beacon received; using IV index %d", self.iv_index)
        if self._beacon_network_id and self._beacon_network_id != self.network_id:
            raise MeshError("proxy belongs to a different mesh network — skipping")

        await asyncio.sleep(0.5)

        # 1. Set Filter Type = whitelist
        pdu = build_proxy_config_pdu(
            self.nid, self.enc_key, self.priv_key,
            self._next_seq(), self.src, self.iv_index,
            PROXY_CFG_SET_FILTER_TYPE, bytes([PROXY_FILTER_WHITELIST]),
        )
        log.info("→ proxy: Set Filter Type = whitelist")
        await client.write_gatt_char(char_in, pdu, response=False)

        # 2. Wait for Filter Status. amaran fixtures (Halo/T2c firmware) set
        #    the filter but never send the status reply, so a timeout here is
        #    fine — proceed regardless (verified against live lights).
        try:
            await asyncio.wait_for(self._filter_status_event.wait(), timeout=0.4)
        except asyncio.TimeoutError:
            log.info("no filter status reply (expected on amaran firmware) — continuing")

        # 3. Whitelist us + broadcast + group-all (light unicast addresses are
        #    added by the caller via add_filter_addresses).
        await self.add_filter_addresses([self.src, 0xFFFF, GROUP_ALL])
        await asyncio.sleep(0.3)
        log.info("proxy filter configured")

    async def add_filter_addresses(self, addresses: list[int]) -> None:
        buf = b"".join(a.to_bytes(2, "big") for a in addresses)
        pdu = build_proxy_config_pdu(
            self.nid, self.enc_key, self.priv_key,
            self._next_seq(), self.src, self.iv_index,
            PROXY_CFG_ADD_ADDRESSES, buf,
        )
        log.info("→ proxy: Add Addresses %s", [hex(a) for a in addresses])
        await self.client.write_gatt_char(self._char_in, pdu, response=False)

    # ── notify handling ─────────────────────────────────────────────────────

    def _on_notify(self, _char, data: bytearray) -> None:
        data = bytes(data)
        ptype = data[0] & 0x3F
        if ptype == PROXY_TYPE_PROXY_CONFIG:
            self._filter_status_event.set()
            return
        iv = parse_iv_index_from_proxy(data)
        if iv is not None:
            self._beacon_network_id = data[3:11]
            if iv != self.iv_index:
                log.info("← Secure Network Beacon — IV Index: %#010x", iv)
            self.iv_index = iv
            self._beacon_event.set()
            return
        if ptype == PROXY_TYPE_NETWORK:
            self._notify_queue.put_nowait(data[1:])

    def _decrypt_network_pdu(self, net: bytes) -> InboundMessage | None:
        """Decrypt an inbound network PDU (from Data Out notifications)."""
        if len(net) < 7 + 6:
            return None
        ivi, nid = net[0] >> 7, net[0] & 0x7F
        if nid != self.nid:
            return None
        # IV index matching the received IVI (handle boundary by parity).
        iv = self.iv_index if (self.iv_index & 1) == ivi else self.iv_index - 1
        if iv < 0:
            return None
        obfuscated, enc = net[1:7], net[7:]
        pecb = compute_pecb(self.priv_key, iv, enc[:7])
        hdr = bytes(o ^ p for o, p in zip(obfuscated, pecb))
        ctl, seq, src = hdr[0] >> 7, int.from_bytes(hdr[1:4], "big"), int.from_bytes(hdr[4:6], "big")
        mic_len = 8 if ctl else 4
        if len(enc) < 2 + 1 + mic_len:
            return None
        try:
            plain = aes_ccm_decrypt(self.enc_key, net_nonce(ctl, hdr[0] & 0x7F, seq, src, iv), enc, mic_len)
        except Exception:
            return None
        dst, lower = int.from_bytes(plain[:2], "big"), plain[2:]
        if ctl or len(lower) < 1 + 4:
            return None
        seg, akf, aid = lower[0] & 0x80, lower[0] & 0x40, lower[0] & 0x3F
        if seg or not akf or aid != self.aid:
            return None  # segmented messages not supported (status replies fit in one)
        try:
            access_pdu = aes_ccm_decrypt(self.app_key, app_nonce(seq, src, dst, iv), lower[1:], 4)
        except Exception:
            return None
        return InboundMessage(seq, src, dst, access_pdu)

    # ── sending ─────────────────────────────────────────────────────────────

    def _next_seq(self) -> int:
        self.seq = (self.seq + 1) & 0xFFFFFF
        return self.seq

    async def send(self, dst: int, opcode: int, params: bytes, retries: int = 3) -> None:
        if not self.client:
            raise MeshError("not connected")
        for attempt in range(retries):
            pdu = build_proxy_pdu(
                self.app_key, self.aid, self.nid, self.enc_key, self.priv_key,
                self._next_seq(), self.src, dst, self.iv_index, opcode, params,
            )
            log.info("→ dst=%#06x op=%#04x try=%d/%d", dst, opcode, attempt + 1, retries)
            await self.client.write_gatt_char(self._char_in, pdu, response=False)
            if attempt + 1 < retries:
                await asyncio.sleep(0.08)

    # Telink 0x26 convenience wrappers (intensity 0..1000)

    async def set_onoff(self, dst: int, on: bool) -> None:
        await self.send(dst, telink.OP_TELINK_CMD, telink.onoff(on))

    async def set_brightness(self, dst: int, intensity: int) -> None:
        await self.send(dst, telink.OP_TELINK_CMD, telink.brightness(intensity))

    async def set_cct(self, dst: int, kelvin: int, intensity: int, gm: int = 0) -> None:
        await self.send(dst, telink.OP_TELINK_CMD, telink.cct(kelvin, intensity, gm))

    async def set_hsi(self, dst: int, hue: float, sat: float, intensity: int) -> None:
        await self.send(dst, telink.OP_TELINK_CMD, telink.hsi(hue, sat, intensity))

    async def request_status(self, dst: int) -> None:
        await self.send(dst, telink.OP_TELINK_CMD, telink.status_request(), retries=1)

    async def collect_status(self, timeout: float = 2.0) -> dict[int, telink.TelinkStatus]:
        """Drain queued notifications, returning decoded light states by src address."""
        states: dict[int, telink.TelinkStatus] = {}
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                net = await asyncio.wait_for(self._notify_queue.get(), timeout=max(0.05, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                break
            msg = self._decrypt_network_pdu(net)
            if msg and msg.opcode == telink.OP_TELINK_CMD:
                st = telink.decode_status(msg.params)
                if st:
                    states[msg.src] = st
        return states

    async def disconnect(self) -> None:
        if self.client:
            try:
                await self.client.disconnect()
            except Exception:
                pass
            self.client = None
