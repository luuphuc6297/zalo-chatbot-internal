"""The thom house look of the rooms platform (docs/contracts.md 14.11).

OpenMausBot (0.1.160 and later) keeps each person's themes as files: <data dir>/themes/<person>/<theme id>/theme.json,
the pictures and fonts the theme loads in assets/ beside it, and <data dir>/themes/<person>/active.json naming the
theme the windows wear. On a server of its own the person is "owner". `rooms-setup` calls install_theme() before the
platform starts, so the platform's windows open in the thom house look:

  tools/openmausbot/theme/theme.json   name, light and dark colours and the font list, without "css"
  tools/openmausbot/theme/theme.css    the stylesheet, joined into the installed theme.json as "css"
  tools/openmausbot/theme/assets/*     the fonts and pictures the stylesheet loads by
                                       url("/api/theme-assets/thom-house/<file>")

What install_theme() never does: it never takes off a look the owner chose (it wears the theme only when active.json
does not exist yet), never rewrites a theme.json the owner changed in Settings -> Appearance (it rewrites only the
exact bytes it wrote last time, recorded in <home>/rooms/theme-installed.json), never removes an asset it did not
ship, and never follows a symbolic link. A problem with the theme never stops the rooms: it is reported in the
summary and the platform opens in its own look.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any

from .config import REPO_ROOT, Config

THEME_ID = "thom-house"
THEME_PERSON = "owner"                                   # the platform's person key on a server of its own
THEME_SOURCE = REPO_ROOT / "tools" / "openmausbot" / "theme"
RECORD_FILE = "theme-installed.json"                     # in <home>/rooms

# The platform's own limits and checks (shared/theme-tokens.ts and shared/theme.ts of openmausbot 0.1.208).
CSS_MAX_CHARS = 100_000
ASSET_MAX_BYTES = 10 * 1024 * 1024
THEME_MAX_BYTES = 40 * 1024 * 1024
ASSETS_MAX = 40
ASSET_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}\.(png|jpe?g|webp|gif|avif|svg|woff2?|ttf|otf)$")
HEX_RE = re.compile(r"^#(?:[0-9a-f]{3}|[0-9a-f]{6})$", re.I)
COLOR_RE = re.compile(r"^[#a-z0-9(),.%\s/+-]+$", re.I)
COLOR_LOAD_RE = re.compile(r"url|image|src|attr", re.I)
FONT_RE = re.compile(r"^[A-Za-z0-9_\s\"',.-]*\Z")                 # JS \w is ASCII
LOADS_BY_NAME_RE = re.compile(r"image-set\(|\bimage\(|\bsrc\(", re.I | re.A)     # JS \b: ASCII words
COLOR_ROLES = frozenset((
    "app", "panel", "frame", "raised", "raised-hover", "card", "inset", "control", "composer", "composer-ring",
    "menu", "menu-hover", "menu-active", "hairline", "edge", "scrollbar",
    "ink", "ink-secondary", "ink-tertiary", "accent", "accent-border", "accent-text", "accent-ink", "focus",
    "bubble-user", "bubble-user-ink", "success", "success-ink", "danger", "danger-ink", "warning",
))
SKINS = frozenset((
    "system", "midnight", "atelier", "foundry", "lagoon", "graphite", "linen", "dusk", "daylight", "meadow", "pop",
    "halloween", "diwali", "aurora", "classic-daylight", "classic-midnight",
))
THEME_KEYS = frozenset(("name", "skin", "canvas", "accent", "colors", "light", "dark", "font", "css"))
VARIANT_KEYS = frozenset(("canvas", "accent", "colors"))
ASSET_PREFIX = f"/api/theme-assets/{THEME_ID}/"
# Rules the window keeps (removeLoads drops kinds with neither declarations nor child rules); @layer is left out
# because layered rules lose to the platform's own.
KNOWN_AT_RULES = frozenset(("font-face", "keyframes", "media", "supports", "container", "property", "starting-style",
                            "scope"))


class ThemeError(Exception):
    pass


# ---------------------------------------------------------------- the theme as shipped

def _code_only(css: str) -> str:
    """The text with comments and quoted strings blanked, as the platform reads it before its checks."""
    out: list[str] = []
    i, n = 0, len(css)
    while i < n:
        ch = css[i]
        if ch == "/" and css.startswith("*", i + 1):
            end = css.find("*/", i + 2)
            i = n if end == -1 else end + 2
            out.append(" ")
            continue
        if ch in "\"'":
            end = i + 1
            while end < n and css[end] != ch and css[end] != "\n":
                end += 2 if css[end] == "\\" else 1
            out.append(ch + " " * max(0, end - i - 1) + ch)
            i = end + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _url_targets(text: str) -> list[str] | None:
    """Every url() argument, or None when one cannot be read cleanly (the platform refuses such a stylesheet)."""
    found: list[str] = []
    lower = text.lower()
    at = lower.find("url(")
    while at != -1:
        i = at + 4
        while i < len(text) and text[i].isspace():
            i += 1
        quote = text[i] if i < len(text) else ""
        if quote in ("\"", "'"):
            close = text.find(quote, i + 1)
            if close == -1:
                return None
            target = text[i + 1:close]
            j = close + 1
            while j < len(text) and text[j].isspace():
                j += 1
            if j >= len(text) or text[j] != ")":
                return None
        else:
            close = text.find(")", i)
            if close == -1:
                return None
            target = text[i:close].strip()
            if re.search(r"[\s\"'(]", target):
                return None
        found.append(target.strip())
        at = lower.find("url(", at + 4)
    return found


def css_problem(css: str, assets: set[str]) -> str | None:
    """Why the platform would refuse or strip part of `css`, else None. Stricter than the platform in one way: a
    url() to a theme file must name this theme and a file that ships with it."""
    if len(css) > CSS_MAX_CHARS:
        return f"theme.css is {len(css)} characters; the platform takes at most {CSS_MAX_CHARS}"
    code = _code_only(css)
    text = re.sub(r"/\*[\s\S]*?\*/", " ", css)
    if re.search(r"@import", code, re.I):
        return "@import is not allowed"
    # The window checks each parsed value with its strings in it: a custom property keeps its backslashes and an
    # escaped quote stays escaped, so those values are dropped, and so is a string that says src( or image(.
    if "\\" in text:
        return "a backslash (the window drops any value that still holds one)"
    if LOADS_BY_NAME_RE.search(text):
        return "image-set(), image() and src() are not allowed, not even inside a string; use url()"
    if re.search(r"[\x00-\x08\x0b\x0e-\x1f\x7f\ufeff]", text):
        return "a control character (the platform and this check read spaces differently around them)"
    for at in re.findall(r"@([a-z-]+)", code, re.I):
        if at.lower() not in KNOWN_AT_RULES:
            return f"@{at}: a kind of rule the window drops (or, @layer, one the platform's rules win over)"
    targets = _url_targets(text)
    if targets is None:
        return "a url() that cannot be read"
    for target in targets:
        if target.lower().startswith("data:") or target.startswith("#"):
            continue
        name = target[len(ASSET_PREFIX):] if target.startswith(ASSET_PREFIX) else None
        if name is None or name not in assets:
            return f"url({target[:80]}) is neither a data: address nor a file of {ASSET_PREFIX}"
    return None


def _color_problem(where: str, value: Any) -> str | None:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 120:
        return f"{where}: a colour of 1 to 120 characters"
    if not COLOR_RE.match(value.strip()) or COLOR_LOAD_RE.search(value):
        return f"{where}: {value!r} is not a CSS colour the platform takes"
    return None


def _variant_problem(where: str, data: Any, keys: frozenset[str]) -> str | None:
    if not isinstance(data, dict):
        return f"{where}: an object"
    extra = sorted(set(data) - keys)
    if extra:
        return f"{where}: unknown keys {extra}"
    for key in ("canvas", "accent"):
        if key in data and not (isinstance(data[key], str) and HEX_RE.match(data[key].strip())):
            return f"{where}.{key}: a hex colour such as #1a2b3c"
    colors = data.get("colors", {})
    if not isinstance(colors, dict):
        return f"{where}.colors: an object"
    for role, value in colors.items():
        if role not in COLOR_ROLES:
            return f"{where}.colors: {role!r} is not a colour role of the platform"
        problem = _color_problem(f"{where}.colors.{role}", value)
        if problem:
            return problem
    return None


def theme_problem(theme: Any, assets: set[str]) -> str | None:
    """Why the platform would not take this theme.json (shared/theme.ts themeFileSchema), else None."""
    if not isinstance(theme, dict):
        return "theme.json must hold an object"
    problem = _variant_problem("theme", theme, THEME_KEYS)
    if problem:
        return problem
    name = theme.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
        return "theme.name: 1 to 60 characters"
    if "skin" in theme and theme["skin"] not in SKINS:
        return f"theme.skin: {theme['skin']!r} is not a skin of the platform"
    for mode in ("light", "dark"):
        if mode in theme:
            problem = _variant_problem(f"theme.{mode}", theme[mode], VARIANT_KEYS)
            if problem:
                return problem
    font = theme.get("font", "")
    if not isinstance(font, str) or len(font.strip()) > 300 or not FONT_RE.match(font.strip()):
        return "theme.font: a font-family list such as \"Montserrat\", sans-serif"
    css = theme.get("css", "")
    if not isinstance(css, str):
        return "theme.css: text"
    return css_problem(css, assets)


def _asset_problem(name: str, data: bytes) -> str | None:
    """The platform checks a theme file's first bytes against its extension; so does this."""
    if not ASSET_NAME_RE.fullmatch(name):
        return f"assets/{name}: not a name the platform takes"
    if len(data) > ASSET_MAX_BYTES:
        return f"assets/{name}: larger than {ASSET_MAX_BYTES} bytes"
    ext = name.rsplit(".", 1)[1]
    head = data[:4096].decode("utf-8", errors="replace").lstrip("﻿").lstrip()
    ok = {
        "woff2": data[:4] == b"wOF2", "woff": data[:4] == b"wOFF", "otf": data[:4] == b"OTTO",
        "ttf": data[:4] in (b"\x00\x01\x00\x00", b"true"), "png": data[:4] == b"\x89PNG",
        "jpg": data[:3] == b"\xff\xd8\xff", "jpeg": data[:3] == b"\xff\xd8\xff", "gif": data[:4] == b"GIF8",
        "webp": data[:4] == b"RIFF" and data[8:12] == b"WEBP", "avif": data[4:8] == b"ftyp",
        "svg": bool(re.match(r"^(<\?xml[^>]*>\s*)?(<!--[\s\S]*?-->\s*)*<svg[\s>]", head, re.I)),
    }[ext]
    return None if ok else f"assets/{name}: its first bytes are not a {ext} file"


def load_source(source: Path = THEME_SOURCE) -> tuple[bytes, dict[str, bytes]]:
    """(theme.json bytes as the platform stores them, {asset name: bytes}). Raises ThemeError."""
    try:
        theme = json.loads((source / "theme.json").read_text(encoding="utf-8"))
        css = (source / "theme.css").read_text(encoding="utf-8")
    except (OSError, ValueError) as e:
        raise ThemeError(f"{source}: theme.json or theme.css is missing or unreadable ({type(e).__name__})") from None
    if not isinstance(theme, dict) or "css" in theme:
        raise ThemeError("tools/openmausbot/theme/theme.json must hold an object without \"css\" (it comes from "
                         "theme.css)")
    assets: dict[str, bytes] = {}
    folder = source / "assets"
    if folder.is_dir():
        for path in sorted(folder.iterdir()):
            if path.name.startswith("."):
                continue
            data = path.read_bytes()
            problem = _asset_problem(path.name, data)
            if problem:
                raise ThemeError(problem)
            assets[path.name] = data
    if len(assets) > ASSETS_MAX:
        raise ThemeError(f"{len(assets)} assets; the platform keeps at most {ASSETS_MAX}")
    if sum(len(d) for d in assets.values()) > THEME_MAX_BYTES:
        raise ThemeError(f"the assets are larger than {THEME_MAX_BYTES} bytes together")
    theme = {**theme, "css": css}
    problem = theme_problem(theme, set(assets))
    if problem:
        raise ThemeError(problem)
    # The platform writes JSON.stringify(parsed, null, 2) + "\n", and zod's parse puts the keys in the schema's order;
    # the same bytes let a later run see that the theme is still the one it wrote, even after the platform saved it.
    return (json.dumps(_schema_order(theme), ensure_ascii=False, indent=2) + "\n").encode("utf-8"), assets


def _schema_order(theme: dict[str, Any]) -> dict[str, Any]:
    """The keys in themeFileSchema's order (zod's output order), the light and dark variants too."""
    def variant(v: dict[str, Any]) -> dict[str, Any]:
        return {k: v[k] for k in ("canvas", "accent", "colors") if k in v}
    return {k: (variant(theme[k]) if k in ("light", "dark") else theme[k])
            for k in ("name", "skin", "canvas", "accent", "colors", "light", "dark", "font", "css") if k in theme}


# ---------------------------------------------------------------- the files in the platform's data folder

def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _regular_bytes(path: Path) -> bytes | None:
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        return path.read_bytes()
    except OSError:
        return None


def _exists(path: Path) -> bool:
    try:
        os.lstat(path)
        return True
    except FileNotFoundError:
        return False


def _real_dir(path: Path) -> None:
    """`path` as a real folder (created with mode 0700); a symbolic link or a file there is refused."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:                            # the platform made it in the meantime
            pass
        st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        raise ThemeError(f"{path} is not a plain folder")


def _write(path: Path, data: bytes) -> None:
    """Atomic write with mode 0600 (a new temp file beside it, then rename): a symbolic link at `path` is replaced,
    never followed."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_record(path: Path) -> dict[str, Any]:
    """{"sha256": of the theme.json written, "assets": {name: sha256 of the bytes written}}; empty when unreadable."""
    data = _regular_bytes(path)
    try:
        record = json.loads(data.decode("utf-8")) if data is not None else {}
    except (ValueError, RecursionError):
        return {"assets": {}}
    if not isinstance(record, dict) or not isinstance(record.get("sha256"), str):
        return {"assets": {}}
    assets = record.get("assets")
    record["assets"] = ({a: h for a, h in assets.items() if ASSET_NAME_RE.fullmatch(a) and isinstance(h, str)}
                        if isinstance(assets, dict) else {})
    return record


def _worn(cfg: Config) -> bool:
    """Whether active.json names this theme: what the platform's windows wear."""
    data = _regular_bytes(themes_dir(cfg) / "active.json")
    try:
        return data is not None and json.loads(data.decode("utf-8")).get("id") == THEME_ID
    except (ValueError, AttributeError):
        return False


def themes_dir(cfg: Config) -> Path:
    return cfg.platform_data_dir / "themes" / THEME_PERSON


def install_theme(cfg: Config, source: Path = THEME_SOURCE) -> dict[str, Any]:
    """Put the thom house theme into the platform's data folder. Returns {"id", "state", "worn"} (plus "reason" with
    state error). state: installed (first time), updated, unchanged, kept (the owner changed it in Settings: left as
    it is) or error. worn: active.json names this theme afterwards. Never raises for a theme problem: the rooms run
    without the look."""
    out: dict[str, Any] = {"id": THEME_ID, "worn": False}
    try:
        theme_bytes, assets = load_source(source)
        if not cfg.platform_data_dir.is_dir():                 # the folder itself may be a link the owner made
            raise ThemeError(f"{cfg.platform_data_dir} is not a folder")
        for folder in (cfg.platform_data_dir / "themes", themes_dir(cfg)):
            _real_dir(folder)
        home = themes_dir(cfg) / THEME_ID
        record_path = cfg.rooms_dir / RECORD_FILE
        record = _read_record(record_path)
        current = _regular_bytes(home / "theme.json")
        if _exists(home / "theme.json") and current is None:
            raise ThemeError(f"{home / 'theme.json'} is not a plain file")
        if current is None and record.get("sha256") and _exists(themes_dir(cfg) / "active.json"):
            out.update(state="kept", worn=_worn(cfg))      # installed before, deleted in Settings: it stays deleted
            return out
        if current is None:
            state = "installed"
        elif current == theme_bytes:
            state = "unchanged"
        elif record.get("sha256") == _sha256(current):
            state = "updated"
        else:
            out.update(state="kept", worn=_worn(cfg))
            return out
        _real_dir(home)
        _real_dir(home / "assets")
        ours = "|".join(re.escape(n) for n in ("theme.json", "active.json", *assets))
        for folder in (home, home / "assets", themes_dir(cfg)):
            for left in folder.glob(".*"):                 # temp files of a run that was killed (see _write)
                if re.fullmatch(rf"\.(?:{ours})\.[a-z0-9_]{{8}}", left.name) and _regular_bytes(left) is not None:
                    left.unlink()
        changed = False
        for name, data in assets.items():
            there = _regular_bytes(home / "assets" / name)
            if there == data:
                continue
            if there is not None and _sha256(there) != record["assets"].get(name):
                continue                                   # the owner's own file under this name: theirs
            _write(home / "assets" / name, data)
            changed = True
        if current != theme_bytes:
            _write(home / "theme.json", theme_bytes)
        for name, wrote in record["assets"].items():       # after theme.json: the new stylesheet no longer loads them
            there = _regular_bytes(home / "assets" / name)
            if name not in assets and there is not None and _sha256(there) == wrote:
                (home / "assets" / name).unlink()
                changed = True
        if state == "unchanged" and changed:
            state = "updated"
        cfg.rooms_dir.mkdir(parents=True, exist_ok=True)
        _write(record_path, (json.dumps({"id": THEME_ID, "sha256": _sha256(theme_bytes),
                                         "assets": {n: _sha256(assets[n]) for n in sorted(assets)}},
                                        indent=2) + "\n").encode("utf-8"))
        active = themes_dir(cfg) / "active.json"
        if not _exists(active):                            # first install: wear it; afterwards the owner chooses
            _write(active, json.dumps({"id": THEME_ID}).encode("utf-8"))
        out.update(state=state, worn=_worn(cfg))
    except Exception as e:                                 # never blocks rooms-setup (14.11)
        out.update(state="error", reason=str(e) if isinstance(e, ThemeError) else type(e).__name__)
    return out
