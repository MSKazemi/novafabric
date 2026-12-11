from __future__ import annotations

import platform
import sys
from dataclasses import dataclass
from typing import Any


@dataclass
class EnvWarning:
    field: str
    recorded: str
    current: str
    severity: str  # "minor" | "major"
    message: str

    def as_dict(self) -> dict[str, str]:
        return {
            "field": self.field,
            "recorded": self.recorded,
            "current": self.current,
            "severity": self.severity,
            "message": self.message,
        }


def _unreadable(field: str, value: Any, expected: str) -> EnvWarning:
    """A recorded field that is present but not the type env.lock defines.

    Names only the type, never the value: env.lock is capsule data, and the
    message is printed by the CLI.
    """
    got = type(value).__name__
    name = field if field == "env.lock" else f"env.lock {field}"
    return EnvWarning(
        field=field,
        recorded=f"<{got}>",
        current="",
        severity="major",
        message=(
            f"{name} is not {expected} (got {got}); "
            "it could not be compared with this host"
        ),
    )


def _section(env_lock: dict[str, Any], name: str, warnings: list[EnvWarning]) -> dict[str, Any]:
    """``env_lock[name]`` when it is a mapping; ``{}`` when absent or null."""
    value = env_lock.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        warnings.append(_unreadable(name, value, "a mapping"))
        return {}
    return value


def _text_field(
    section: dict[str, Any], name: str, key: str, warnings: list[EnvWarning]
) -> str:
    """``section[key]`` when it is a string; ``""`` when absent or null."""
    value = section.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        warnings.append(_unreadable(f"{name}.{key}", value, "a string"))
        return ""
    return value


class EnvironmentResolver:
    """Compare recorded env.lock fields against the current runtime environment."""

    def check(self, env_lock: Any) -> list[EnvWarning]:
        """Warnings for every recorded field that differs from this host.

        A field that is absent (or null) was not recorded and is not compared. A
        field that is present but malformed -- ``python: null`` is absent, but
        ``python: 3.12`` or ``version: 3.12`` (a YAML float) is not -- is never
        read as matching: it gets a ``major`` warning saying it could not be
        compared, instead of a traceback or silence.
        """
        warnings: list[EnvWarning] = []
        if not isinstance(env_lock, dict):
            warnings.append(_unreadable("env.lock", env_lock, "a mapping"))
            return warnings
        self._check_python(env_lock, warnings)
        self._check_os(env_lock, warnings)
        return warnings

    def _check_python(self, env_lock: dict[str, Any], warnings: list[EnvWarning]) -> None:
        python = _section(env_lock, "python", warnings)
        recorded_py = _text_field(python, "python", "version", warnings)
        current_py = platform.python_version()
        if recorded_py and recorded_py != current_py:
            recorded_parts = recorded_py.split(".")
            current_parts = current_py.split(".")
            severity = "major" if recorded_parts[:2] != current_parts[:2] else "minor"
            warnings.append(EnvWarning(
                field="python.version",
                recorded=recorded_py,
                current=current_py,
                severity=severity,
                message=f"Python version changed: {recorded_py} → {current_py}",
            ))

        recorded_impl = _text_field(python, "python", "interpreter", warnings)
        current_impl = platform.python_implementation().lower()
        current_impl_norm = "cpython" if current_impl == "cpython" else "pypy3"
        if recorded_impl and recorded_impl != current_impl_norm:
            warnings.append(EnvWarning(
                field="python.interpreter",
                recorded=recorded_impl,
                current=current_impl_norm,
                severity="major",
                message=f"Python interpreter changed: {recorded_impl} → {current_impl_norm}",
            ))

    def _check_os(self, env_lock: dict[str, Any], warnings: list[EnvWarning]) -> None:
        host = _section(env_lock, "host", warnings)
        recorded_os = _text_field(host, "host", "os", warnings)
        current_os = sys.platform
        current_os_norm = (
            "linux" if current_os.startswith("linux") else
            "darwin" if current_os == "darwin" else
            "windows" if current_os.startswith("win") else
            "linux"
        )
        if recorded_os and recorded_os != current_os_norm:
            warnings.append(EnvWarning(
                field="host.os",
                recorded=recorded_os,
                current=current_os_norm,
                severity="major",
                message=f"OS changed: {recorded_os} → {current_os_norm}",
            ))
