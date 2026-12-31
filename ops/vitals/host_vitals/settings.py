"""Read the settings file and the token."""

import configparser
import re
import stat
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})
TOKEN = re.compile(r"[A-Za-z0-9_\-]{32,200}$")


class SettingsError(Exception):
    """The settings can't be used as they are."""


class Settings(NamedTuple):
    """What the program needs to know."""

    url: str
    token: str
    state_dir: Path


def _check_url(url: str) -> None:
    """Accept https only, except to this machine for tests."""
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError as error:
        raise SettingsError("url has a host or port that can't be read") from error
    if parts.query or parts.fragment:
        raise SettingsError("url must end with its path, without ? or #")
    if parts.scheme == "https" and parts.hostname and not parts.username:
        return
    if parts.scheme == "http" and parts.hostname in LOOPBACK:
        return
    raise SettingsError("url must start with https:// and name a host")


def _read_token(path: Path) -> str:
    """Read the token, refusing a file that anyone on the server could read."""
    try:
        mode = path.stat().st_mode
        token = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError) as error:
        raise SettingsError(f"can't read the token in {path}") from error
    if mode & (stat.S_IRWXO | stat.S_IWGRP):
        raise SettingsError(f"{path} must not be open to other accounts (use mode 0440)")
    if not TOKEN.match(token):
        raise SettingsError(f"{path} doesn't hold a token of 32 or more letters and digits")
    return token


def load(path: Path) -> Settings:
    """Read the settings.

    Args:
        path: An ini file whose [vitals] section has url, token_file, and state_dir.

    Returns:
        The settings with the token.

    Raises:
        SettingsError: If anything is missing or unsafe. The message never has the token.
    """
    parser = configparser.ConfigParser(interpolation=None)
    try:
        with path.open(encoding="utf-8") as handle:
            parser.read_file(handle)
        section = parser["vitals"]
        url, token_file, state = section["url"], section["token_file"], section["state_dir"]
    except (OSError, UnicodeDecodeError, configparser.Error) as error:
        raise SettingsError(f"can't read {path}: {type(error).__name__}") from error
    except KeyError as error:
        raise SettingsError(f"{path} has no {error}") from error
    _check_url(url)
    state_dir = Path(state)
    if not state_dir.is_absolute() or not state_dir.is_dir():
        raise SettingsError("state_dir must be the full path of a folder that exists")
    return Settings(url, _read_token(Path(token_file)), state_dir)
