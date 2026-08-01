"""Crypto + protocol tests using the independently verified vectors from
wesbos/amaran-BLE-control DIRECT-BLE-CONTROL.md."""

from amaran_cli.crypto import k2, k4
from amaran_cli import telink
from amaran_cli.mesh import (
    MeshController, build_proxy_pdu, build_proxy_config_pdu,
    PROXY_TYPE_NETWORK, PROXY_TYPE_PROXY_CONFIG,
)

# Reference keys + expected derivations (from the wesbos project docs)
NET_KEY = "0D8094267D3F4EA5B06B324C8C0AD926"
APP_KEY = "AB1C91DC421149FF87694B05A236F214"
EXP_NID = 0x3B
EXP_ENC = "ce1a0749c640a23be0bdf1c7c95fce93"
EXP_PRIV = "96b5a15d3b3d3fa366251132ba16491c"
EXP_AID = 0x03


def test_k2_vectors():
    nid, enc, priv = k2(bytes.fromhex(NET_KEY))
    assert nid == EXP_NID
    assert enc.hex() == EXP_ENC
    assert priv.hex() == EXP_PRIV


def test_k4_vector():
    assert k4(bytes.fromhex(APP_KEY)) == EXP_AID


def test_telink_onoff():
    assert telink.onoff(True) == bytes([0x8D, 0, 0, 0, 0, 0, 0, 0, 0x01, 0x8C])
    assert telink.onoff(False) == bytes([0x8C, 0, 0, 0, 0, 0, 0, 0, 0x00, 0x8C])


def test_telink_brightness_checksum():
    p = telink.brightness(750)
    assert p[9] == 0x8F
    assert p[0] == sum(p[1:10]) & 0xFF
    assert (((p[8] << 2) | (p[7] >> 6)) == 750)


def test_telink_cct_encoding():
    p = telink.cct(5600, 1000)
    assert p[9] == 0x82
    assert p[0] == sum(p[1:10]) & 0xFF
    low = int.from_bytes(p[:8], "little")
    assert ((low >> 52) & 0x3FF) == 560  # kelvin/10
    assert ((low >> 45) & 0x7F) == 10  # gm neutral


def test_telink_status_roundtrip():
    # cct() builder output should decode via decode_status (cmd 0x82 -> 0x02)
    p = bytearray(telink.cct(4300, 130, 5))
    p[9] = 0x02  # status replies report mode in low bits
    p[0] = sum(p[1:10]) & 0xFF
    st = telink.decode_status(bytes(p))
    assert st is not None and not st.is_hs
    assert st.cct_kelvin == 4300
    assert st.intensity == 130
    assert st.gm == 5


def test_proxy_pdu_selfdecrypt():
    """Build a full proxy PDU and decrypt it back — validates the whole
    network+transport crypto path against itself."""
    ctl = MeshController(NET_KEY, APP_KEY)
    assert ctl.nid == EXP_NID and ctl.aid == EXP_AID
    params = telink.onoff(True)
    pdu = build_proxy_pdu(
        ctl.app_key, ctl.aid, ctl.nid, ctl.enc_key, ctl.priv_key,
        seq=100, src=0x0001, dst=0xC000, iv_index=0,
        opcode=telink.OP_TELINK_CMD, params=params,
    )
    assert pdu[0] == PROXY_TYPE_NETWORK
    msg = ctl._decrypt_network_pdu(pdu[1:])
    assert msg is not None
    assert msg.src == 0x0001 and msg.dst == 0xC000 and msg.seq == 100
    assert msg.opcode == telink.OP_TELINK_CMD
    assert msg.params == params


def test_proxy_config_pdu_shape():
    ctl = MeshController(NET_KEY, APP_KEY)
    pdu = build_proxy_config_pdu(
        ctl.nid, ctl.enc_key, ctl.priv_key, seq=1, src=0x0001, iv_index=0,
        opcode=0x00, params=b"\x00",
    )
    assert pdu[0] == PROXY_TYPE_PROXY_CONFIG
    assert len(pdu) == 1 + 1 + 6 + 2 + 2 + 4  # hdr + netpdu
