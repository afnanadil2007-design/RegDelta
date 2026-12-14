"""Private, persistent credentials for the fixed hosted adapters."""

import argparse
import fcntl
import getpass
import json
import os
import re
import stat
import tempfile
import warnings
from pathlib import Path


def config_path() -> Path:
    root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    if not root.is_absolute():
        root = Path.home() / ".config"
    return checked_config_path(root / "regdelta" / "providers.json")


def checked_config_path(path: Path) -> Path:
    repo = Path(__file__).resolve().parents[3]
    if not path.is_absolute() or path.parent.resolve().is_relative_to(repo):
        raise ValueError("Provider credentials must be stored outside the checkout.")
    return path


def valid_key(key: object) -> bool:
    return isinstance(key, str) and bool(re.fullmatch(r"[!-~]{1,4096}", key))


def read_credentials(path: Path) -> dict[str, dict[str, str]]:
    folder = path.parent.lstat()
    if (
        not stat.S_ISDIR(folder.st_mode)
        or folder.st_uid != os.getuid()
        or stat.S_IMODE(folder.st_mode) != 0o700
    ):
        raise ValueError("Provider configuration directory must be owner-only (0700).")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or info.st_size > 16384
        ):
            raise ValueError("Provider configuration must be an owner-only regular file (0600).")
        data = json.loads(stream.read(16385))
    if not isinstance(data, dict) or not data.keys() <= {"groq", "cloudflare"}:
        raise ValueError("Invalid provider configuration.")
    for provider, entry in data.items():
        keys = {"key"} if provider == "groq" else {"key", "account"}
        if not isinstance(entry, dict) or entry.keys() != keys or not valid_key(entry["key"]):
            raise ValueError("Invalid provider credential.")
        if provider == "cloudflare" and (
            not isinstance(entry["account"], str)
            or not re.fullmatch(r"[0-9a-f]{32}", entry["account"])
        ):
            raise ValueError("Invalid Cloudflare account ID.")
    return data


def write_credentials(path: Path, data: dict[str, dict[str, str]]) -> None:
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            json.dump(data, file)
            file.flush()
            os.fsync(file.fileno())
            read_credentials(temp)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Configure a Free-plan RegDelta provider once.")
    parser.add_argument("provider", choices=("groq", "cloudflare"))
    parser.add_argument("--revoke", action="store_true")
    args = parser.parse_args()
    directory = None
    try:
        path = config_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fcntl.flock(directory, fcntl.LOCK_EX)
        try:
            data = read_credentials(path)
        except FileNotFoundError:
            data = {}
        if args.revoke:
            data.pop(args.provider, None)
        else:
            if (
                input(
                    "Is this a Free-plan account, with permission for approved excerpts (yes/no)? "
                )
                != "yes"
            ):
                raise SystemExit("Configuration unchanged.")
            entry = {}
            if args.provider == "cloudflare":
                entry["account"] = input("Cloudflare account ID: ").strip()
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                entry["key"] = getpass.getpass("Existing API key (hidden): ").strip()
            data[args.provider] = entry
        write_credentials(path, data)
    except (OSError, ValueError, EOFError, getpass.GetPassWarning):
        raise SystemExit(
            "Configuration unchanged. Check terminal input and file permissions."
        ) from None
    finally:
        if directory is not None:
            os.close(directory)
    print(f"{args.provider} configuration {'revoked' if args.revoke else 'stored'}.")


if __name__ == "__main__":
    main()
