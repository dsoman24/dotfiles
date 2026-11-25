"""Offline headless Neovim test harness (stdlib only, Python 3.9+)."""

from __future__ import annotations

from dataclasses import dataclass
import functools
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from tests.common import IsolatedEnv, NVIM_DIR, can_connect_unix_socket

_DEFAULT_FAKE_LAZY = """local M = { _calls = { setup = {}, load = {} } }
function M.setup(opts)
  table.insert(M._calls.setup, opts)
  vim.g.lazy_did_setup = true
end
function M.load(opts)
  table.insert(M._calls.load, opts)
end
return M
"""

_WRAPPER_PREAMBLE = """
local _out_path = vim.env.NVIM_TEST_OUT
local _T = {}

function _T.capture_notify()
  local msgs = {}
  local orig = vim.notify
  vim.notify = function(msg, level, opts)
    table.insert(msgs, { msg = tostring(msg), level = level, opts = opts })
  end
  return msgs, function()
    vim.notify = orig
  end
end

function _T.stub(tbl, key, fn)
  local orig = tbl[key]
  tbl[key] = fn
  return function()
    tbl[key] = orig
  end
end

function _T.wait(pred, timeout_ms)
  return vim.wait(timeout_ms or 2000, pred, 10)
end

function _T.write_json(payload)
  local f = assert(io.open(_out_path, "w"))
  f:write(vim.json.encode(payload))
  f:close()
end

_G._T = _T
"""


@functools.lru_cache(maxsize=1)
def nvim_bin() -> str | None:
    return shutil.which("nvim")


@functools.lru_cache(maxsize=1)
def nvim_version() -> tuple[int, int, int] | None:
    nb = nvim_bin()
    if not nb:
        return None
    try:
        out = subprocess.check_output([nb, "--version"], text=True, stderr=subprocess.STDOUT)
    except (OSError, subprocess.CalledProcessError):
        return None
    m = re.search(r"NVIM v(\d+)\.(\d+)\.(\d+)", out)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def requires_nvim(min_version: tuple[int, ...] = (0, 11)):
    """Skip test if nvim is absent or older than min_version."""
    ver = nvim_version()
    if ver is None:
        return unittest.skip("nvim not installed")
    if ver < tuple(min_version):
        req = ".".join(str(x) for x in min_version)
        got = ".".join(str(x) for x in ver)
        return unittest.skip(f"requires nvim >= {req} (found {got})")
    return lambda obj: obj


def requires_nvim_socket(min_version: tuple[int, ...] = (0, 11)):
    ver = nvim_version()
    if ver is None:
        return unittest.skip("nvim not installed")
    if ver < tuple(min_version):
        req = ".".join(map(str, min_version))
        got = ".".join(map(str, ver))
        return unittest.skip(f"requires nvim >= {req} (found {got})")
    ok, reason = can_connect_unix_socket()
    if not ok:
        return unittest.skip(reason)
    return lambda obj: obj


@dataclass(frozen=True)
class NvimResult:
    returncode: int
    ok: bool
    data: Any
    error: str | None
    stdout: str
    stderr: str


class NvimRunner:
    """Run isolated, offline Neovim Lua test chunks with structured JSON output."""

    def __init__(
        self,
        iso: IsolatedEnv,
        *,
        config_mode: Literal["symlink", "copy", "none"] = "symlink",
        seed_fake_lazy: bool = True,
    ) -> None:
        self.iso = iso
        self.config_dir = iso.config / "nvim"
        self._seq = 0
        if config_mode == "symlink":
            if self.config_dir.exists() or self.config_dir.is_symlink():
                if self.config_dir.is_symlink() or self.config_dir.is_file():
                    self.config_dir.unlink()
                else:
                    shutil.rmtree(self.config_dir)
            self.config_dir.symlink_to(NVIM_DIR)
        elif config_mode == "copy":
            if self.config_dir.exists() or self.config_dir.is_symlink():
                if self.config_dir.is_symlink() or self.config_dir.is_file():
                    self.config_dir.unlink()
                else:
                    shutil.rmtree(self.config_dir)
            shutil.copytree(NVIM_DIR, self.config_dir)
        elif config_mode == "none":
            self.config_dir.mkdir(parents=True, exist_ok=True)
        else:
            raise ValueError(f"Unknown config_mode: {config_mode!r}")

        if seed_fake_lazy:
            self.seed_fake_lazy()

    def seed_fake_lazy(self, body: str | None = None) -> Path:
        lazy_lua = self.iso.data / "nvim" / "lazy" / "lazy.nvim" / "lua" / "lazy" / "init.lua"
        lazy_lua.parent.mkdir(parents=True, exist_ok=True)
        lazy_lua.write_text(body if body is not None else _DEFAULT_FAKE_LAZY, encoding="utf-8")
        return lazy_lua

    def run_lua(
        self,
        code: str,
        *,
        load_init: bool = False,
        mode: Literal["headless", "script"] = "headless",
        prepend_config_rtp: bool = True,
        preloads: Mapping[str, str] | None = None,
        cwd: Path | None = None,
        extra_env: Mapping[str, str | None] | None = None,
        path: str | None = None,
        args: Sequence[str] = (),
        timeout: float = 10.0,
        check: bool = True,
    ) -> NvimResult:
        nb = nvim_bin()
        assert nb is not None, "nvim binary required"
        self._seq += 1
        out_file = self.iso.tmp / f"nvim_out_{self._seq}.json"
        wrapper = self.iso.tmp / f"nvim_wrap_{self._seq}.lua"
        body_file = self.iso.tmp / f"nvim_body_{self._seq}.lua"
        body_file.write_text(code, encoding="utf-8")

        parts = [_WRAPPER_PREAMBLE]
        if prepend_config_rtp and not load_init:
            parts.append(f"vim.opt.rtp:prepend({str(self.config_dir)!r})\n")
        if preloads:
            for mod_name, mod_src in preloads.items():
                mod_file = self.iso.tmp / f"preload_{self._seq}_{mod_name.replace('.', '_')}.lua"
                mod_file.write_text(mod_src, encoding="utf-8")
                parts.append(
                    f"package.loaded[{mod_name!r}] = nil\n"
                    f"package.preload[{mod_name!r}] = function() return assert(loadfile({str(mod_file)!r}))() end\n"
                )
        parts.append(
            f"""
local _chunk, _load_err = loadfile({str(body_file)!r})
if not _chunk then
  _T.write_json({{ ok = false, error = tostring(_load_err) }})
  {"os.exit(1)" if mode == "script" else "vim.cmd('cquit 1')"}
end
local _ok, _res = xpcall(_chunk, debug.traceback)
if _ok then
  _T.write_json({{ ok = true, data = _res }})
else
  _T.write_json({{ ok = false, error = tostring(_res) }})
  {"os.exit(1)" if mode == "script" else "vim.cmd('cquit 1')"}
end
"""
        )
        wrapper.write_text("\n".join(parts), encoding="utf-8")

        if mode == "script":
            cmd = [nb, "-l", str(wrapper), *args]
        else:
            cmd = [nb, "--headless", "-i", "NONE", "-n"]
            if not load_init:
                cmd += ["-u", "NONE"]
            cmd += [*args, "-c", f"lua dofile({json.dumps(str(wrapper), ensure_ascii=False)})", "-c", "qa!"]

        env_extra: dict[str, str | None] = {"NVIM_TEST_OUT": str(out_file)}
        if extra_env:
            env_extra.update(extra_env)
        env = self.iso.base_env(
            env_extra,
            path=path if path is not None else self.iso.sanitize_path(),
        )
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd is not None else str(self.iso.root),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

        ok = False
        data: Any = None
        err: str | None = None
        if out_file.exists():
            raw = out_file.read_text(encoding="utf-8")
            if raw.strip():
                parsed = json.loads(raw)
                ok = bool(parsed.get("ok"))
                data = parsed.get("data")
                err = parsed.get("error")
        if not ok and err is None:
            err = f"nvim exited rc={proc.returncode}; stderr={proc.stderr!r}; stdout={proc.stdout!r}"

        result = NvimResult(
            returncode=proc.returncode,
            ok=ok and proc.returncode == 0,
            data=data,
            error=err,
            stdout=proc.stdout,
            stderr=proc.stderr,
        )
        if check and not result.ok:
            raise AssertionError(
                f"Neovim Lua test failed (rc={result.returncode}):\n"
                f"error: {result.error}\n"
                f"stderr: {result.stderr}\n"
                f"stdout: {result.stdout}"
            )
        return result
