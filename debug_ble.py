"""Debug round 2: tolerate missing Filter Status; dump ALL notify channels
including the Telink Online Status characteristic (0x2ADC)."""
import asyncio
import os
import sys

sys.path.insert(0, "src")
from amaran_cli.mesh import (
    MeshController, build_proxy_config_pdu, PROXY_DATA_IN, PROXY_DATA_OUT,
)
from amaran_cli import telink
from amaran_cli.config import load_config

cfg = load_config()
ctl = MeshController(cfg["netKey"], cfg["appKey"])

ONLINE_STATUS = "00002adc-0000-1000-8000-00805f9b34fb"
DEVICE_NAME = "00002a00-0000-1000-8000-00805f9b34fb"


async def main():
    from bleak import BleakClient
    devices = await MeshController.scan(timeout=5.0)
    dev = None
    prefer = os.environ.get("AMARAN_DEBUG_UUID")  # macOS BLE UUID of a known light
    for d, adv in devices:
        if d.address == prefer:
            dev = d
    dev = dev or devices[0][0]
    print("connecting:", dev.address)
    client = BleakClient(dev, timeout=10)
    await client.connect()

    def dump(tag):
        def cb(char, data):
            b = bytes(data)
            extra = ""
            if tag == "mesh":
                msg = ctl._decrypt_network_pdu(b[1:])
                if msg:
                    extra = f"  DECRYPTED src={msg.src:#06x} dst={msg.dst:#06x} op={msg.opcode:#x} params={msg.params.hex()}"
                    st = telink.decode_status(msg.params)
                    if st:
                        extra += f"  STATUS={st}"
            print(f"  [{tag}] {b.hex()}{extra}")
        return cb

    await client.start_notify(PROXY_DATA_OUT, dump("mesh"))
    try:
        await client.start_notify(ONLINE_STATUS, dump("online"))
        print("subscribed to online status too")
    except Exception as e:
        print("online status subscribe failed:", e)

    ctl.seq = 14000000
    print("Set Filter Type (whitelist)")
    await client.write_gatt_char(PROXY_DATA_IN, build_proxy_config_pdu(
        ctl.nid, ctl.enc_key, ctl.priv_key, ctl._next_seq(), 0x0001, 0, 0x00, b"\x00"), response=False)
    await asyncio.sleep(1.5)

    print("Add Addresses [0x0001, 0xffff, 0xc000, 4, 6, 8]")
    addrs = b"".join(a.to_bytes(2, "big") for a in [0x0001, 0xFFFF, 0xC000, 4, 6, 8])
    await client.write_gatt_char(PROXY_DATA_IN, build_proxy_config_pdu(
        ctl.nid, ctl.enc_key, ctl.priv_key, ctl._next_seq(), 0x0001, 0, 0x01, addrs), response=False)
    await asyncio.sleep(1.5)

    ctl.client = client  # enable ctl.send
    ctl._char_in = PROXY_DATA_IN

    print("status request → 6 (t2c)")
    await ctl.send(6, telink.OP_TELINK_CMD, telink.status_request(), retries=1)
    await asyncio.sleep(2)

    print("status request → 4 (halo2)")
    await ctl.send(4, telink.OP_TELINK_CMD, telink.status_request(), retries=1)
    await asyncio.sleep(2)

    print("status request → 8 (halo3)")
    await ctl.send(8, telink.OP_TELINK_CMD, telink.status_request(), retries=1)
    await asyncio.sleep(3)

    print("listening 5 more seconds...")
    await asyncio.sleep(5)
    await client.disconnect()

asyncio.run(main())
