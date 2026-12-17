"""Write the thom house OpenMausBot theme as one importable file (docs/contracts.md 14.11).

  python3 -I scripts/export_theme.py [OUT]       default OUT: thom-house.mausbot-theme.json

The file is OpenMausBot's own export format ({"mausbotTheme": 1, "id", "theme", "assets": {name: data: address}}),
so the owner can load the look on any OpenMausBot 0.1.160 or later without this repository: Settings -> Appearance
-> Import, then wear "thom house". The theme goes through the same checks as rooms-setup's install (room_theme.py).
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "apps" / "runner"))

from runner import room_theme  # noqa: E402

EXPORT_VERSION = 1
# The platform's THEME_ASSET_TYPES (shared/theme-tokens.ts)
ASSET_TYPES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp", "gif": "image/gif",
               "avif": "image/avif", "svg": "image/svg+xml", "woff": "font/woff", "woff2": "font/woff2", "ttf": "font/ttf",
               "otf": "font/otf"}


def export(out: Path) -> dict:
    theme_bytes, assets = room_theme.load_source()
    doc = {
        "mausbotTheme": EXPORT_VERSION,
        "id": room_theme.THEME_ID,
        "theme": json.loads(theme_bytes),
        "assets": {name: f"data:{ASSET_TYPES[name.rsplit('.', 1)[1]]};base64,"
                         f"{base64.b64encode(data).decode('ascii')}" for name, data in sorted(assets.items())},
    }
    out.write_text(json.dumps(doc, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"file": str(out), "bytes": out.stat().st_size, "assets": len(assets)}


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("thom-house.mausbot-theme.json")
    print(json.dumps(export(target)))
