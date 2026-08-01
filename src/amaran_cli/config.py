"""Config: lights.json load/save + one-time extraction from amaran.db."""

import json
import os
import re
import sqlite3
from pathlib import Path

CONFIG_PATH = Path(os.environ.get("AMARAN_CONFIG", Path.home() / ".config" / "amaran" / "lights.json"))


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(
            f"{CONFIG_PATH} not found. Run `amaran setup` to import from the amaran Desktop database."
        )
    with open(CONFIG_PATH) as f:
        return json.load(f)


def save_config(config: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w") as f:
        json.dump(config, f, indent=2)
        f.write("\n")


def find_amaran_db() -> Path | None:
    base = Path.home() / "Library" / "Application Support" / "amaran Desktop"
    if not base.is_dir():
        return None
    for db in sorted(base.glob("*/amaran.db")):
        return db
    return None


def _slug(name: str) -> str:
    """'amaran Halo 60x #3' -> 'halo60x-3'"""
    s = re.sub(r"^amaran\s+", "", name.strip(), flags=re.I)
    s = s.replace("#", "").strip()
    s = re.sub(r"\s+", "-", s.lower())
    return s


def import_from_db(db_path: Path | None = None) -> dict:
    """Read mesh keys + fixtures + group address out of the desktop app's DB."""
    db_path = db_path or find_amaran_db()
    if not db_path:
        raise FileNotFoundError("amaran.db not found — is the amaran Desktop app installed and logged in?")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        mesh = con.execute("select net_key, app_key from mesh where net_key is not null limit 1").fetchone()
        if not mesh:
            raise ValueError("no mesh network found in amaran.db")
        fixtures = con.execute(
            "select name, mac_address, node_address from fixtures where state != 0 order by node_address"
        ).fetchall()
        group = con.execute(
            "select node_address from groups where name = 'All' limit 1"
        ).fetchone()
    finally:
        con.close()

    config = {
        "netKey": mesh[0],
        "appKey": mesh[1],
        "groupAll": group[0] if group else 0xC000,
        "lights": [
            {"key": _slug(name), "name": name.strip(), "mac": mac, "address": addr}
            for name, mac, addr in fixtures
        ],
    }
    return config


def match_lights(config: dict, target: str) -> list[dict]:
    """Match a target string against configured lights (case-insensitive
    substring of key or name). Empty/'all' matches everything."""
    target = (target or "").strip().lower()
    if target in ("", "all", "*"):
        return list(config["lights"])
    hits = [
        l for l in config["lights"]
        if target in l["key"].lower() or target in l["name"].lower()
    ]
    return hits
