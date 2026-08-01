"""amaran — direct BLE mesh control of amaran lights.

Usage:
  amaran on  [target]              turn lights on
  amaran off [target]              turn lights off
  amaran bright <0-100> [target]   set brightness %
  amaran cct <0-100> <kelvin> [--gm -10..10] [target]
  amaran hsi <0-100> <hue> <sat> [target]   (T2c only)
  amaran status [target]           query current light states
  amaran scan                      show nearby mesh lights
  amaran lights                    list configured lights
  amaran setup                     import mesh keys from the desktop app DB
  amaran repl                      stay connected; run commands interactively

Target defaults to "all". Substrings match: `halo` hits both Halos, `t2c`
hits the tube. The amaran Desktop app must be quit — it holds the BLE link.
"""

import argparse
import asyncio
import logging
import sys

from . import telink
from .config import load_config, save_config, import_from_db, match_lights, CONFIG_PATH
from .mesh import MeshController, MeshError, GROUP_ALL

log = logging.getLogger("amaran.cli")


def pct(v: str) -> float:
    f = float(v)
    if not 0 <= f <= 100:
        raise argparse.ArgumentTypeError("must be 0-100")
    return f


def intensity(p: float) -> int:
    return round(p * 10)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="amaran", description="Direct BLE control of amaran lights")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd")

    for name in ("on", "off"):
        sp = sub.add_parser(name)
        sp.add_argument("target", nargs="?", default="all")

    sp = sub.add_parser("bright", aliases=["b"])
    sp.add_argument("level", type=pct)
    sp.add_argument("target", nargs="?", default="all")

    sp = sub.add_parser("cct")
    sp.add_argument("level", type=pct)
    sp.add_argument("kelvin", type=int)
    sp.add_argument("--gm", type=int, default=0, help="green/magenta -10..+10 (T2c only)")
    sp.add_argument("target", nargs="?", default="all")

    sp = sub.add_parser("hsi")
    sp.add_argument("level", type=pct)
    sp.add_argument("hue", type=float)
    sp.add_argument("sat", type=pct)
    sp.add_argument("target", nargs="?", default="all")

    sp = sub.add_parser("status", aliases=["st"])
    sp.add_argument("target", nargs="?", default="all")

    sub.add_parser("scan")
    sub.add_parser("lights")
    sub.add_parser("setup")
    sub.add_parser("repl")
    return p


async def ensure_connected(cfg: dict) -> MeshController:
    ctl = MeshController(cfg["netKey"], cfg["appKey"])
    macs = [l["mac"] for l in cfg["lights"]]
    last_err = None
    for attempt in range(2):
        devices = await MeshController.scan(timeout=6.0 if attempt == 0 else 9.0)
        try:
            await ctl.connect(devices, preferred_macs=macs)
            light_addrs = [l["address"] for l in cfg["lights"]]
            if light_addrs:
                await ctl.add_filter_addresses(light_addrs)
            return ctl
        except MeshError as e:
            last_err = e
            log.info("scan/connect attempt %d failed: %s", attempt + 1, e)
    raise last_err


def resolve_dests(cfg: dict, target: str) -> list[int]:
    """Target 'all' -> the mesh group address; otherwise matching unicast addresses."""
    if target.strip().lower() in ("all", "*", ""):
        return [cfg.get("groupAll", GROUP_ALL)]
    lights = match_lights(cfg, target)
    if not lights:
        raise MeshError(f"no light matches '{target}' (see `amaran lights`)")
    return [l["address"] for l in lights]


async def run_command(cfg: dict, args) -> str:
    ctl = await ensure_connected(cfg)
    try:
        return await run_command_live(cfg, ctl, args)
    finally:
        await ctl.disconnect()


async def run_command_live(cfg: dict, ctl: MeshController, args) -> str:
    dests = resolve_dests(cfg, args.target)

    if args.cmd == "on":
        for d in dests:
            await ctl.set_onoff(d, True)
        return f"on → {args.target}"

    if args.cmd == "off":
        for d in dests:
            await ctl.set_onoff(d, False)
        return f"off → {args.target}"

    if args.cmd in ("bright", "b"):
        for d in dests:
            await ctl.set_brightness(d, intensity(args.level))
        return f"{args.level:g}% → {args.target}"

    if args.cmd == "cct":
        for d in dests:
            await ctl.set_cct(d, args.kelvin, intensity(args.level), args.gm)
        gm = f" gm{args.gm:+d}" if args.gm else ""
        return f"{args.level:g}% {args.kelvin}K{gm} → {args.target}"

    if args.cmd == "hsi":
        for d in dests:
            await ctl.set_hsi(d, args.hue, args.sat, intensity(args.level))
        return f"{args.level:g}% h{args.hue:g}° s{args.sat:g}% → {args.target}"

    if args.cmd in ("status", "st"):
        # Query each light individually (replies are unicast back to us).
        lights = match_lights(cfg, args.target)
        if not lights:
            raise MeshError(f"no light matches '{args.target}'")
        for l in lights:
            await ctl.request_status(l["address"])
            await asyncio.sleep(0.15)
        states = await ctl.collect_status(timeout=2.5)
        lines = []
        for l in lights:
            st = states.get(l["address"])
            if st is None:
                lines.append(f"{l['key']}: no reply")
            elif not st.on:
                lines.append(f"{l['key']}: off")
            elif st.is_hs:
                lines.append(f"{l['key']}: on · {st.intensity / 10:g}% · h{st.hue}° s{st.sat}%")
            else:
                gm = f" gm{st.gm:+d}" if st.gm else ""
                lines.append(f"{l['key']}: on · {st.intensity / 10:g}% · {st.cct_kelvin}K{gm}")
        return "\n".join(lines)

    raise MeshError(f"unknown command {args.cmd}")


async def cmd_scan() -> str:
    devices = await MeshController.scan(timeout=6.0)
    if not devices:
        return "no mesh lights found (bluetooth on? amaran Desktop app quit?)"
    lines = []
    for dev, adv in devices:
        mfr = ""
        for cid, data in (adv.manufacturer_data or {}).items():
            mfr += f" mfr[{cid:#06x}]={data.hex()}"
        lines.append(f"{adv.local_name or dev.name or '?'}  {dev.address}  rssi={adv.rssi}{mfr}")
    return "\n".join(lines)


def cmd_lights(cfg: dict) -> str:
    lines = [f"group 'All' → {cfg.get('groupAll', GROUP_ALL):#06x}"]
    for l in cfg["lights"]:
        lines.append(f"{l['key']:<12} addr {l['address']:<3} {l['mac']}  {l['name']}")
    return "\n".join(lines)


async def cmd_repl(cfg: dict) -> None:
    parser = build_parser()
    ctl = await ensure_connected(cfg)
    print("connected — type commands like `bright 50` or `cct 80 5600 t2c`; `q` to quit")
    try:
        while True:
            try:
                line = await asyncio.to_thread(input, "amaran> ")
            except (EOFError, KeyboardInterrupt):
                break
            line = line.strip()
            if not line:
                continue
            if line in ("q", "quit", "exit"):
                break
            try:
                args, _ = parser.parse_known_args(line.split())
                if args.cmd in ("status", "st", "on", "off", "bright", "b", "cct", "hsi"):
                    print(await run_command_live(cfg, ctl, args))
                else:
                    print("commands: on off bright cct hsi status | q to quit")
            except SystemExit:
                print("bad args")
            except Exception as e:
                print(f"error: {e}")
    finally:
        await ctl.disconnect()


def main() -> None:
    args = build_parser().parse_args()
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(message)s",
        stream=sys.stderr,
    )

    if not args.cmd:
        build_parser().print_help()
        return

    try:
        if args.cmd == "setup":
            cfg = import_from_db()
            save_config(cfg)
            print(f"imported {len(cfg['lights'])} lights → {CONFIG_PATH}")
            print(cmd_lights(cfg))
            return

        if args.cmd == "scan":
            print(asyncio.run(cmd_scan()))
            return

        cfg = load_config()

        if args.cmd == "lights":
            print(cmd_lights(cfg))
            return
        if args.cmd == "repl":
            asyncio.run(cmd_repl(cfg))
            return

        out = asyncio.run(run_command(cfg, args))
        print(out)
    except FileNotFoundError as e:
        sys.exit(f"error: {e}")
    except MeshError as e:
        sys.exit(f"error: {e}")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
