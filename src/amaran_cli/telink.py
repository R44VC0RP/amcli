"""Telink proprietary opcode 0x26 packet builders + status decoder.

Ported byte-for-byte from wesbos/amaran-BLE-control src/telink.ts, which was
cross-checked against the amaran Desktop app's PyMeshSDK. Every builder
returns a 10-byte payload: p[0] is a checksum (sum of p[1..9] & 0xff) and
p[9] is the command type.
"""

from dataclasses import dataclass

OP_TELINK_CMD = 0x26


def _checksum(p: bytearray) -> int:
    return sum(p[1:10]) & 0xFF


def _finalize(p: bytearray) -> bytes:
    p[0] = _checksum(p)
    return bytes(p)


def status_request() -> bytes:
    """Status-request (cmd_type 0x0e). The fixture replies with its current
    state addressed to the provisioner (0x0001)."""
    p = bytearray(10)
    p[9] = 0x0E
    return _finalize(p)


def onoff(on: bool) -> bytes:
    """On/off (cmd_type 0x8c)."""
    p = bytearray(10)
    p[8] = 0x01 if on else 0x00
    p[9] = 0x8C
    return _finalize(p)


def brightness(intensity: int) -> bytes:
    """Brightness (cmd_type 0x8f). intensity 0..1000."""
    v = max(0, min(1000, round(intensity)))
    p = bytearray(10)
    p[7] = (v & 3) << 6
    p[8] = (v >> 2) & 0xFF
    p[9] = 0x8F
    return _finalize(p)


def cct(kelvin: int, intensity: int, gm_offset: int = 0) -> bytes:
    """CCT + green/magenta (cmd_type 0x82). kelvin in K, intensity 0..1000,
    gm_offset -10..+10 (0 = neutral).

    The CCT field is kelvin/10 ("telink CCT", 80..2000) packed into bits
    52-61 of the low 64. Raw kelvin overflows that 10-bit field.
    """
    v = max(0, min(1000, round(intensity)))

    tcct = (kelvin + 5) // 10  # truncated division, matches firmware C code
    tcct = max(80, min(2000, tcct))

    g = round(gm_offset) + 10  # -10..+10 -> 0..20 (neutral 10)
    g = max(0, min(20, g))
    gm_flag = 0  # always use the green-side field

    low = (v & 3) << 62
    high = 0x8200 | ((v >> 2) & 0xFF)
    if tcct < 1001:
        low |= tcct << 52
        high |= (tcct >> 12) & 0xFF
    else:
        low |= ((tcct + 0x18) & 0x3FF) << 52
        low |= 0x0000040000000000
    low |= (gm_flag & 1) << 43
    low |= (g & 0x7F) << 45

    p = bytearray(10)
    for i in range(8):
        p[i] = (low >> (i * 8)) & 0xFF
    p[8] = high & 0xFF
    p[9] = (high >> 8) & 0xFF
    return _finalize(p)


def hsi(hue_deg: float, saturation: float, intensity: int) -> bytes:
    """HSI/color (cmd_type 0x81). hue 0..360, saturation 0..100, intensity 0..1000."""
    v = max(0, min(1000, round(intensity)))
    h = max(0, min(360, round(hue_deg))) & 0x1FF
    s = max(0, min(100, round(saturation))) & 0x7F

    p = bytearray(10)
    p[5] = (s & 3) << 6
    p[6] = ((h & 7) << 5) | ((s >> 2) & 0x1F)
    p[7] = ((h >> 3) & 0x3F) | ((v & 3) << 6)
    p[8] = (v >> 2) & 0xFF
    p[9] = 0x81
    return _finalize(p)


@dataclass
class TelinkStatus:
    on: bool
    is_hs: bool  # True: HSI/color; False: CCT
    intensity: int  # 0..1000
    cct_kelvin: int  # CCT mode
    gm: int  # -10..+10, 0 neutral (CCT mode)
    hue: int  # 0..360 (HSI mode)
    sat: int  # 0..100 (HSI mode)
    command_type: int  # raw p[9] & 0x7f


def decode_status(p: bytes) -> TelinkStatus | None:
    """Decode a 10-byte Telink status payload. Returns None for bad checksums
    or non-state replies (e.g. the 0x0a diagnostic page)."""
    if len(p) < 10 or p[0] != (sum(p[1:10]) & 0xFF):
        return None

    cmd = p[9] & 0x7F
    low = 0
    for i in range(8):
        low |= p[i] << (i * 8)
    high = p[8] | (p[9] << 8)
    on = ((low >> 8) & 1) == 1

    if cmd == 0x02:  # CCT
        cct_raw = (low >> 52) & 0x3FF
        cct_flag = (low >> 42) & 1
        telink_cct = cct_raw + 1000 if cct_flag else cct_raw  # kelvin/10
        intensity = ((high << 2) | ((low >> 62) & 3)) & 0x3FF
        gm = max(-10, min(10, ((low >> 45) & 0x7F) - 10))
        return TelinkStatus(on, False, intensity, telink_cct * 10, gm, 0, 0, cmd)

    if cmd == 0x01:  # HSI
        sat = ((p[6] & 0x1F) << 2) | ((p[5] >> 6) & 0x03)
        hue = ((p[7] & 0x3F) << 3) | ((p[6] >> 5) & 0x07)
        v = (p[8] << 2) | ((p[7] >> 6) & 0x03)
        return TelinkStatus(on, True, min(v, 1000), 0, 0, min(hue, 360), min(sat, 100), cmd)

    return None
