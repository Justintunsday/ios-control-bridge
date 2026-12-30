"""Dynamic RootHide / Rootless jailbreak bootstrap prefix discovery.

Resolution order (zero hardcoded /var/jb assumptions in callers):
  1. Environment override (ICB_BOOTSTRAP_ROOT / IOS_CONTROL_BRIDGE_BOOTSTRAP_ROOT)
  2. `jbroot /` command (RootHide official runtime resolver)
  3. Ancestor `.jbroot-<hex>` directory or sibling `.jbroot` symlink of the active
     executable / script / package path
  4. Fallback check for `/var/jb` (Dopamine / Rootless)
  5. Otherwise `(None, "none")` (stock iOS or non-jailbroken host)
"""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys

JBROOT_DIR_PATTERN = re.compile(r"^\.jbroot-[0-9A-Fa-f]+$")
ENV_OVERRIDE_KEYS = ("ICB_BOOTSTRAP_ROOT", "IOS_CONTROL_BRIDGE_BOOTSTRAP_ROOT")
VALID_TYPES = ("roothide", "rootless", "none")


def _normalize_prefix(raw):
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or not text.startswith("/"):
        return None
    normalized = text.rstrip("/") or "/"
    return normalized


def _infer_bootstrap_type(prefix):
    explicit = os.environ.get("ICB_BOOTSTRAP_TYPE", "").strip().lower()
    if explicit in VALID_TYPES and explicit != "none":
        return explicit
    if prefix == "/var/jb":
        return "rootless"
    path = Path(prefix)
    if JBROOT_DIR_PATTERN.match(path.name) or any(JBROOT_DIR_PATTERN.match(p) for p in path.parts):
        return "roothide"
    if (path / ".jbroot").exists():
        return "roothide"
    return "roothide"


def _from_env():
    for key in ENV_OVERRIDE_KEYS:
        if key in os.environ:
            raw = os.environ.get(key, "").strip()
            if not raw or raw.lower() == "none":
                return True, None, "none"
            normalized = _normalize_prefix(raw)
            if normalized is None:
                return True, None, "none"
            return True, normalized, _infer_bootstrap_type(normalized)
    return False, None, "none"


def _from_jbroot_command():
    jbroot_cmd = shutil.which("jbroot")
    if not jbroot_cmd:
        return None, "none"
    try:
        completed = subprocess.run(
            [jbroot_cmd, "/"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, "none"
    if completed.returncode != 0:
        return None, "none"
    prefix = _normalize_prefix(completed.stdout)
    if not prefix or prefix == "/":
        return None, "none"
    return prefix, _infer_bootstrap_type(prefix)


def _candidate_paths():
    candidates = []
    for raw in (sys.executable, sys.argv[0] if sys.argv else None, __file__):
        if raw:
            try:
                candidates.append(Path(raw).resolve())
            except OSError:
                try:
                    candidates.append(Path(raw))
                except OSError:
                    pass
    return candidates


def _from_path_ancestors(candidates=None):
    for candidate in (candidates if candidates is not None else _candidate_paths()):
        # Check ancestors for .jbroot-<hex>
        for parent in (candidate, *candidate.parents):
            if JBROOT_DIR_PATTERN.match(parent.name):
                return str(parent), "roothide"
        # Check sibling .jbroot symlink in the executable/script directory
        base_dir = candidate if candidate.is_dir() else candidate.parent
        marker = base_dir / ".jbroot"
        try:
            if marker.is_symlink() or marker.exists():
                resolved = marker.resolve(strict=True)
                if resolved.is_dir():
                    prefix = _normalize_prefix(str(resolved))
                    if prefix and prefix != "/":
                        return prefix, _infer_bootstrap_type(prefix)
        except OSError:
            pass
    return None, "none"


def detect_bootstrap():
    """Return `(bootstrap_prefix, bootstrap_type)` where type is roothide|rootless|none."""
    overridden, env_prefix, env_type = _from_env()
    if overridden:
        return env_prefix, env_type

    cmd_prefix, cmd_type = _from_jbroot_command()
    if cmd_prefix is not None:
        return cmd_prefix, cmd_type

    path_prefix, path_type = _from_path_ancestors()
    if path_prefix is not None:
        return path_prefix, path_type

    if Path("/var/jb").is_dir():
        return "/var/jb", "rootless"

    return None, "none"


def bootstrap_prefix():
    prefix, _ = detect_bootstrap()
    return prefix


def bootstrap_type():
    _, btype = detect_bootstrap()
    return btype


def jbpath(*relative_parts):
    """Join relative path components onto the active bootstrap prefix, or None."""
    prefix, _ = detect_bootstrap()
    if not prefix:
        return None
    cleaned = [str(part).lstrip("/") for part in relative_parts if str(part).lstrip("/")]
    return Path(prefix, *cleaned)


def resolve_helper(env_var, binary_name, project_root, *, installed_names=None):
    """Resolve a native helper binary path without hardcoding /var/jb.

    Order:
      1. Explicit environment variable (`env_var`)
      2. Active bootstrap prefix (`usr/libexec/ios-control-bridge/<name>`,
         `usr/local/bin/<name>`, `usr/bin/<name>`)
      3. Checkout build directory (`<project_root>/build/native/<name>`)
    """
    configured = os.environ.get(env_var)
    if configured:
        return Path(configured).expanduser()

    names = list(installed_names) if installed_names else [binary_name]
    prefix, _ = detect_bootstrap()
    if prefix:
        base = Path(prefix)
        for rel_dir in ("usr/libexec/ios-control-bridge", "usr/local/bin", "usr/bin"):
            for name in names:
                candidate = base / rel_dir / name
                if candidate.is_file():
                    return candidate

    local = Path(project_root) / "build/native" / binary_name
    if local.is_file():
        return local

    if prefix:
        return Path(prefix) / "usr/libexec/ios-control-bridge" / binary_name
    return local


def resolve_tweak_path(filename):
    """Locate a tweak dylib/plist inside the active bootstrap prefix."""
    prefix, _ = detect_bootstrap()
    if not prefix:
        return None
    base = Path(prefix)
    candidates = [
        base / "usr/lib/TweakInject" / filename,
        base / "Library/MobileSubstrate/DynamicLibraries" / filename,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def resolve_spring_runtime_dir(env_var="ICB_ELLEKIT_DIR"):
    """Resolve the SpringBoard IPC directory for RootHide and Rootless.

    On RootHide, `/var/mobile/Library/ios-control-bridge` avoids both `/var/jb`
    and Darwin's 104-byte `sockaddr_un.sun_path` limit with long `.jbroot-<hex>` paths.
    On Rootless, existing `/var/jb/var/run/ios-control-bridge` remains supported.
    """
    configured = os.environ.get(env_var)
    if configured:
        return Path(configured).expanduser()

    prefix, btype = detect_bootstrap()
    mobile_dir = Path("/var/mobile/Library/ios-control-bridge")
    if btype == "roothide":
        return mobile_dir
    if prefix:
        jb_run = Path(prefix) / "var/run/ios-control-bridge"
        if (jb_run / "spring.sock").exists() or jb_run.is_dir():
            return jb_run
        if mobile_dir.is_dir():
            return mobile_dir
        return jb_run
    return mobile_dir


def resolve_executable(name, *fallback_rel_paths):
    """Find a system or jailbreak executable (e.g., sysctl, sudo, killall)."""
    found = shutil.which(name)
    if found:
        return found
    candidates = []
    for rel in fallback_rel_paths:
        candidates.append("/" + rel.lstrip("/"))
    prefix, _ = detect_bootstrap()
    if prefix:
        for rel in fallback_rel_paths:
            candidates.append(str(Path(prefix) / rel.lstrip("/")))
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return None
