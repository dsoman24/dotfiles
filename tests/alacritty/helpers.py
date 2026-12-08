"""Test harness for the alacritty package (TOML configs, theme, and links scripts)."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from typing import Any, Mapping, Sequence

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

from tests.common import ALACRITTY_BIN_DIR, ALACRITTY_CONFIG_DIR, ALACRITTY_DIR, IsolatedEnv

THEME_BIN = ALACRITTY_BIN_DIR / "theme"
LINKS_BIN = ALACRITTY_BIN_DIR / "links"
ALACRITTY_TOML = ALACRITTY_CONFIG_DIR / "alacritty.toml"
ALACRITTY_GITIGNORE = ALACRITTY_DIR / ".gitignore"
REAL_THEMES_DIR = ALACRITTY_CONFIG_DIR / "themes"


def requires_tomllib(obj: Any) -> Any:
    """Skip test when stdlib tomllib (Python 3.11+) is unavailable."""
    return unittest.skipUnless(tomllib is not None, "stdlib tomllib requires Python 3.11+")(obj)


class AlacrittyHarness:
    """Isolated environment for testing alacritty scripts without touching $HOME or live tmux."""

    def __init__(self, prefix: str = "alacritty_test_") -> None:
        self.iso = IsolatedEnv(prefix=prefix)
        # Never mutate the host's real macOS dark/light appearance during tests.
        self.iso.add_script_shim("osascript", "#!/bin/sh\nexit 0\n")

    def cleanup(self) -> None:
        self.iso.cleanup()

    def __enter__(self) -> AlacrittyHarness:
        return self

    def __exit__(self, *exc: object) -> None:
        self.cleanup()

    def stage_themes(
        self,
        *,
        include_real: bool = True,
        extra_themes: Mapping[str, str] | None = None,
        xdg_config_home: Path | None = None,
    ) -> Path:
        """Create isolated alacritty/themes dir with optional symlinks to real themes."""
        cfg_root = Path(xdg_config_home) if xdg_config_home is not None else self.iso.config
        themes_dir = cfg_root / "alacritty" / "themes"
        themes_dir.mkdir(parents=True, exist_ok=True)
        if include_real:
            for src in sorted(REAL_THEMES_DIR.glob("*.toml")):
                dst = themes_dir / src.name
                if dst.exists() or dst.is_symlink():
                    dst.unlink()
                dst.symlink_to(src)
        if extra_themes:
            for name, content in extra_themes.items():
                fname = name if name.endswith(".toml") else f"{name}.toml"
                (themes_dir / fname).write_text(content, encoding="utf-8")
        return themes_dir

    def install_tmux_shim(
        self,
        *,
        set_rc: int = 0,
        show_rc: int = 0,
        tmux_dir: Path | None = None,
        listener_rc: int = 0,
        create_listener: bool = False,
        set_stderr: str = "",
        show_stderr: str = "",
        listener_stderr: str = "",
        log_env: Sequence[str] = (),
    ) -> tuple[Path, Path | None]:
        """Install a recording tmux dispatcher shim and optional recording theme_listeners.sh."""
        listener_log: Path | None = None
        if create_listener:
            if tmux_dir is None:
                tmux_dir = self.iso.root / "fake_tmux_dir"
            scripts_dir = tmux_dir / "scripts"
            scripts_dir.mkdir(parents=True, exist_ok=True)
            listener_log = self.iso.root / "listener_calls.log"
            listener = scripts_dir / "theme_listeners.sh"
            lines = [
                "#!/usr/bin/env bash",
                f'printf \'%s\\n\' "$*" >> "{listener_log}"',
            ]
            if listener_stderr:
                escaped = listener_stderr.replace("'", "'\\''")
                lines.append(f"printf '%s' '{escaped}' >&2")
            lines.append(f"exit {listener_rc}")
            listener.write_text("\n".join(lines) + "\n", encoding="utf-8")
            listener.chmod(0o755)

        rules: list[dict[str, Any]] = [
            {"prefix": ["set", "-s", "theme"], "stdout": "", "stderr": set_stderr, "rc": set_rc},
            {
                "exact": ["show", "-gv", "@tmux_dir"],
                "stdout": f"{tmux_dir}\n" if tmux_dir is not None else "",
                "stderr": show_stderr,
                "rc": show_rc,
            },
        ]
        shim = self.iso.add_dispatcher(
            "tmux",
            rules=rules,
            default={"stdout": "", "rc": 1},
            log_env=log_env,
        )
        return shim, listener_log

    def run_theme(
        self,
        args: Sequence[str] = (),
        *,
        extra_env: Mapping[str, str | None] | None = None,
        path: str | None = None,
        cwd: str | Path | None = None,
        timeout: float = 10.0,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(THEME_BIN), *args],
            cwd=str(cwd) if cwd is not None else str(self.iso.root),
            env=self.iso.base_env(extra_env, path=path),
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def run_links(
        self,
        args: Sequence[str] = (),
        *,
        extra_env: Mapping[str, str | None] | None = None,
        path: str | None = None,
        cwd: str | Path | None = None,
        timeout: float = 10.0,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(LINKS_BIN), *args],
            cwd=str(cwd) if cwd is not None else str(self.iso.root),
            env=self.iso.base_env(extra_env, path=path),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
