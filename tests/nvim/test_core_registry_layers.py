"""Unit tests for core/registry.lua, core/layers.lua, and core/path.lua."""

from __future__ import annotations

import unittest

from tests.common import IsolatedEnv, NVIM_DIR, make_git_repo
from tests.nvim.helpers import NvimRunner, requires_nvim


@requires_nvim((0, 11))
class TestCoreRegistry(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_reg_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)

    def test_provide_get_call_hooks_dump_and_reload_reset(self) -> None:
        res = self.runner.run_lua(
            """
            local msgs = _T.capture_notify()
            local reg = require("core.registry")

            -- Absent returns default; false is preserved (does NOT fall back to default)
            assert(reg.get("missing", "def") == "def")
            reg.provide("flag", false)
            assert(reg.get("flag", true) == false)

            -- Duplicate provide warns (WARN=3) and last wins
            reg.provide("k", 1)
            reg.provide("k", 2)
            assert(reg.get("k") == 2)

            -- provide(k, nil) warns once when overwriting, clears provider, and re-providing does not warn
            local warns_before_clear = #msgs
            reg.provide("k", nil)
            local cleared_get = reg.get("k", "fallback_after_nil")
            local warns_after_clear = #msgs
            reg.provide("k", 3)
            local warns_after_reprovide = #msgs

            -- call(): variadic + multi-return, non-fn passthrough, fallback fn/value
            reg.provide("adder", function(a, b) return a + b, a * b end)
            local s, p = reg.call("adder", nil, 3, 4)
            assert(s == 7 and p == 12)
            assert(reg.call("k", 99) == 3)
            assert(reg.call("no_fn", function(x) return x .. "!" end, "hi") == "hi!")
            assert(reg.call("no_val", "fallback") == "fallback")

            -- on/run: ordering + multi-arg + pcall isolation (ERROR=4) + unknown hook no-op
            local order = {}
            reg.on("ev", function(a, b) table.insert(order, ("1:%s:%d"):format(a, b)) end)
            reg.on("ev", function() error("boom") end)
            reg.on("ev", function(a, b) table.insert(order, ("3:%s:%d"):format(a, b)) end)
            reg.run("ev", "ok", 42)
            reg.run("unknown_hook", 123)

            local dump1 = reg.dump()

            -- Reload clears module-local state
            package.loaded["core.registry"] = nil
            local reg2 = require("core.registry")
            local dump2 = reg2.dump()

            return {
              msgs = msgs,
              cleared_get = cleared_get,
              clear_warn_delta = warns_after_clear - warns_before_clear,
              reprovide_warn_delta = warns_after_reprovide - warns_after_clear,
              order = order,
              dump1 = dump1,
              dump2 = dump2,
            }
            """
        )
        d = res.data
        self.assertEqual(d["cleared_get"], "fallback_after_nil")
        self.assertEqual(d["clear_warn_delta"], 1)
        self.assertEqual(d["reprovide_warn_delta"], 0)
        self.assertEqual(d["order"], ["1:ok:42", "3:ok:42"])
        self.assertEqual(d["dump1"]["providers"], ["adder", "flag", "k"])
        self.assertEqual(d["dump1"]["hooks"], {"ev": 3})
        self.assertEqual(d["dump2"]["providers"], [])
        self.assertFalse(d["dump2"]["hooks"])
        warn_msgs = [m for m in d["msgs"] if "provided twice" in m["msg"]]
        self.assertEqual(len(warn_msgs), 2)
        self.assertTrue(all(m["level"] == 3 for m in warn_msgs))
        err_msgs = [m for m in d["msgs"] if "listener 2 failed" in m["msg"]]
        self.assertEqual(len(err_msgs), 1)
        self.assertEqual(err_msgs[0]["level"], 4)


@requires_nvim((0, 11))
class TestCoreLayers(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_layers_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="none", seed_fake_lazy=False)
        lua_dir = self.runner.config_dir / "lua"
        lua_dir.mkdir(parents=True, exist_ok=True)
        (lua_dir / "core").symlink_to(NVIM_DIR / "lua" / "core")

    def _add_layer(self, name: str, body: str) -> None:
        d = self.runner.config_dir / "lua" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "layer.lua").write_text(body, encoding="utf-8")

    def test_discovery_ordering_disable_symlinks_errors_and_lockfile(self) -> None:
        lua_dir = self.runner.config_dir / "lua"
        # Regular file, dir without layer.lua, dot-dir, and dir-named layer.lua/ must be silently ignored
        (lua_dir / "stray.lua").write_text("return {}\n", encoding="utf-8")
        (lua_dir / "empty_dir").mkdir()
        self._add_layer(".hidden", '_G.hidden_loaded = true; error("must not load dot-dir")\n')
        (lua_dir / "dir_entrypoint" / "layer.lua").mkdir(parents=True)

        # Alphabetical layers + enabled forms + lockfile + setup=nil + error cases
        self._add_layer(
            "10_alpha",
            'return { plugins = "10_alpha.plugins", lockfile = true, setup = function() table.insert(_G.order, "10_alpha") end }\n',
        )
        self._add_layer(
            "12_enabled_bool",
            'return { enabled = true, setup = function() table.insert(_G.order, "12_enabled_bool") end }\n',
        )
        self._add_layer("15_disabled_bool", 'return { enabled = false, setup = function() error("must not run") end }\n')
        self._add_layer("16_disabled_fn", 'return { enabled = function() return false end, setup = function() error("must not run") end }\n')
        self._add_layer("17_bad_nontable", 'return "not a table"\n')
        self._add_layer("18_bad_setup", 'return { setup = function() error("setup_boom") end }\n')
        self._add_layer("19_bad_enabled", 'return { enabled = function() error("enabled_boom") end }\n')
        self._add_layer("19b_syntax_err", "return { broken = \n")
        self._add_layer(
            "20_beta",
            'return { enabled = function() return true end, plugins = "20_beta.plugins", lockfile = true, setup = function() table.insert(_G.order, "20_beta") end }\n',
        )
        self._add_layer("25_nosetup", 'return { plugins = "25_nosetup.plugins", lockfile = false }\n')
        self._add_layer("foo", '_G.foo_loaded = true; return { setup = function() table.insert(_G.order, "foo") end }\n')
        self._add_layer("foobar", 'return { setup = function() table.insert(_G.order, "foobar") end }\n')

        # Symlinked layer dir (e.g. Stow) + broken symlink (safely skipped)
        ext = self.iso.root / "ext_layer"
        ext.mkdir()
        (ext / "layer.lua").write_text(
            'return { setup = function() table.insert(_G.order, "30_sym") end }\n',
            encoding="utf-8",
        )
        (lua_dir / "30_sym").symlink_to(ext)
        (lua_dir / "40_broken").symlink_to(self.iso.root / "nonexistent_target")

        res = self.runner.run_lua(
            """
            local msgs = _T.capture_notify()
            _G.order = {}
            local layers = require("core.layers")
            layers.load()
            local first_names = layers.names()
            local first_imports = layers.imports()
            local first_msgs = vim.deepcopy(msgs)

            -- Repeated M.load() resets active list (idempotent, no duplicates)
            layers.load()
            local second_names = layers.names()
            local second_imports = layers.imports()

            return {
              order = _G.order,
              foo_loaded = _G.foo_loaded == true,
              hidden_loaded = _G.hidden_loaded == true,
              names = first_names,
              second_names = second_names,
              imports = first_imports,
              second_imports = second_imports,
              lockfile = layers.lockfile(),
              msgs = first_msgs,
            }
            """,
            extra_env={"NVIM_DISABLE_LAYERS": " , foo ,  "},
        )
        d = res.data
        self.assertFalse(d["foo_loaded"], "disabled layer must never be require()d")
        self.assertFalse(d["hidden_loaded"], "dot-directory layer must be silently ignored")
        expected_active = ["10_alpha", "12_enabled_bool", "20_beta", "25_nosetup", "30_sym", "foobar"]
        self.assertEqual(d["names"], expected_active)
        self.assertEqual(d["second_names"], expected_active)
        expected_imports = [
            {"import": "10_alpha.plugins"},
            {"import": "20_beta.plugins"},
            {"import": "25_nosetup.plugins"},
        ]
        self.assertEqual(d["imports"], expected_imports)
        self.assertEqual(d["second_imports"], expected_imports)
        # Alphabetically last active layer owning a lockfile wins (20_beta); 25_nosetup has lockfile=false
        self.assertTrue(d["lockfile"].endswith("/lua/20_beta/lazy-lock.json"), d["lockfile"])
        # Dot-dir and dir-named layer.lua/ must NOT emit any error notification
        self.assertFalse(any(".hidden" in m["msg"] or "dir_entrypoint" in m["msg"] for m in d["msgs"]))
        for bad_name in ("17_bad_nontable", "18_bad_setup", "19_bad_enabled", "19b_syntax_err"):
            matches = [m for m in d["msgs"] if bad_name in m["msg"]]
            self.assertEqual(len(matches), 1, f"expected 1 error for {bad_name}, got {d['msgs']}")
            self.assertEqual(matches[0]["level"], 4)

    def test_lockfile_nil_and_disable_layers_unset_and_multi_token(self) -> None:
        self._add_layer("a", "return { lockfile = false }\n")
        self._add_layer("b", "return {}\n")
        self._add_layer("c", "return {}\n")
        self._add_layer("d", "return {}\n")

        # Unset NVIM_DISABLE_LAYERS loads all layers; lockfile() returns nil when none own one
        res_unset = self.runner.run_lua(
            """
            local layers = require("core.layers")
            layers.load()
            return { names = layers.names(), lockfile = layers.lockfile() }
            """,
            extra_env={"NVIM_DISABLE_LAYERS": None},
        )
        self.assertEqual(res_unset.data["names"], ["a", "b", "c", "d"])
        self.assertIsNone(res_unset.data.get("lockfile"))

        # Multi-token space + comma NVIM_DISABLE_LAYERS="a b,c" skips a, b, c and keeps d
        res_multi = self.runner.run_lua(
            """
            local layers = require("core.layers")
            layers.load()
            return { names = layers.names(), lockfile = layers.lockfile() }
            """,
            extra_env={"NVIM_DISABLE_LAYERS": "a b,c"},
        )
        self.assertEqual(res_multi.data["names"], ["d"])
        self.assertIsNone(res_multi.data.get("lockfile"))


@requires_nvim((0, 11))
class TestCorePath(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_path_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)

    def test_display_home_relative_registry_and_workspace_root(self) -> None:
        in_home = self.iso.home / "work" / "app.lua"
        in_home.parent.mkdir(parents=True)
        in_home.write_text("return 1\n", encoding="utf-8")
        outside = self.iso.root / "outside.lua"
        outside.write_text("return 2\n", encoding="utf-8")
        false_case = self.iso.home / "work" / "false_case.lua"
        false_case.write_text("return 3\n", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            local path = require("core.path")
            local reg = require("core.registry")
            local hr_home = path.home_relative({str(in_home)!r})
            local hr_out = path.home_relative({str(outside)!r})

            local d_nil = path.display(nil)
            local d_empty = path.display("")
            local d_home = path.display({str(in_home)!r})
            local d_out = path.display({str(outside)!r})
            local d_unnamed_buf = path.buf_display(0)
            local d_noarg_buf = path.buf_display()

            -- Explicit non-current buffer handle
            local other_buf = vim.api.nvim_create_buf(true, false)
            vim.api.nvim_buf_set_name(other_buf, {str(in_home)!r})
            local d_other_buf = path.buf_display(other_buf)

            -- Registry provider overrides display and falls back when returning nil OR false
            reg.provide("path.display", function(p)
              if p and p:match("app%.lua$") then return "CUSTOM:app" end
              if p and p:match("false_case%.lua$") then return false end
              return nil
            end)
            local d_custom = path.display({str(in_home)!r})
            local d_fb_nil = path.display({str(outside)!r})
            local d_fb_false = path.display({str(false_case)!r})

            local ws_nil = path.workspace_root({str(in_home)!r})
            reg.provide("workspace_root", function(p) return "WS:" .. tostring(p) end)
            local ws_val = path.workspace_root("x")

            return {{
              hr_home = hr_home,
              hr_out = hr_out,
              d_nil = d_nil,
              d_empty = d_empty,
              d_home = d_home,
              d_out = d_out,
              d_unnamed_buf = d_unnamed_buf,
              d_noarg_buf = d_noarg_buf,
              d_other_buf = d_other_buf,
              d_custom = d_custom,
              d_fb_nil = d_fb_nil,
              d_fb_false = d_fb_false,
              ws_nil = ws_nil,
              ws_val = ws_val,
            }}
            """
        )
        d = res.data
        self.assertEqual(d["hr_home"], "~/work/app.lua")
        self.assertEqual(d["hr_out"], str(outside))
        self.assertEqual(d["d_nil"], "[No Name]")
        self.assertEqual(d["d_empty"], "[No Name]")
        self.assertEqual(d["d_home"], "~/work/app.lua")
        self.assertEqual(d["d_out"], str(outside))
        self.assertEqual(d["d_unnamed_buf"], "[No Name]")
        self.assertEqual(d["d_noarg_buf"], "[No Name]")
        self.assertEqual(d["d_other_buf"], "~/work/app.lua")
        self.assertEqual(d["d_custom"], "CUSTOM:app")
        self.assertEqual(d["d_fb_nil"], str(outside))
        self.assertEqual(d["d_fb_false"], "~/work/false_case.lua")
        self.assertIsNone(d.get("ws_nil"))
        self.assertEqual(d["ws_val"], "WS:x")

    def test_vcs_detection_cache_markers_getcwd_and_edge_paths(self) -> None:
        # 1. Pure git repo
        git_repo = make_git_repo(self.iso.root / "g_repo", self.iso)
        g_sub = git_repo / "src" / "main.lua"
        g_sub.parent.mkdir(parents=True)
        g_sub.write_text("", encoding="utf-8")

        # 2. Outer .jj repo containing a CLOSER nested .git repo (nearest marker must win!)
        outer_jj = self.iso.root / "outer_jj"
        (outer_jj / ".jj").mkdir(parents=True)
        inner_git = make_git_repo(outer_jj / "nested_git", self.iso)
        inner_file = inner_git / "a.lua"
        inner_file.write_text("", encoding="utf-8")

        # 3. Colocated .jj + .git in the same dir -> jj wins
        colo = self.iso.root / "colo"
        (colo / ".jj").mkdir(parents=True)
        (colo / ".git").mkdir(parents=True)
        colo_file = colo / "c.lua"
        colo_file.write_text("", encoding="utf-8")

        # 4. .jj regular file must be ignored; .git regular file (worktree/submodule) must be accepted
        jj_file_dir = self.iso.root / "jj_regfile"
        jj_file_dir.mkdir()
        (jj_file_dir / ".jj").write_text("not a dir\n", encoding="utf-8")
        jj_file_target = jj_file_dir / "x.lua"
        jj_file_target.write_text("", encoding="utf-8")

        git_wt_dir = self.iso.root / "git_worktree"
        git_wt_dir.mkdir()
        (git_wt_dir / ".git").write_text("gitdir: /tmp/elsewhere\n", encoding="utf-8")
        git_wt_target = git_wt_dir / "w.lua"
        git_wt_target.write_text("", encoding="utf-8")

        # 5. Non-repo dir
        plain = self.iso.root / "plain"
        plain.mkdir()
        plain_file = plain / "p.lua"
        plain_file.write_text("", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            local stat_calls = 0
            local orig_stat = vim.uv.fs_stat
            vim.uv.fs_stat = function(...)
              stat_calls = stat_calls + 1
              return orig_stat(...)
            end

            local path = require("core.path")

            -- Bare relative filename inside git repo, then :cd to plain dir (must not be stale under ".")
            vim.cmd.cd({str(g_sub.parent)!r})
            local rel_in_git = path.vcs("main.lua")
            -- vcs(nil) and vcs("") fall back to getcwd()
            local nil_in_git = path.vcs(nil)
            local empty_in_git = path.vcs("")

            -- Positive cache hit: second lookup in same dir makes 0 fs_stat calls
            stat_calls = 0
            local cached_git = path.vcs({str(g_sub)!r})
            local positive_cache_stats = stat_calls

            vim.cmd.cd({str(plain)!r})
            local rel_in_plain = path.vcs("p.lua")
            local nil_in_plain = path.vcs(nil)
            -- Negative cache hit: second lookup in plain dir makes 0 fs_stat calls
            stat_calls = 0
            local cached_plain = path.vcs({str(plain_file)!r})
            local negative_cache_stats = stat_calls

            -- Bare directory path without and with trailing slashes
            local dir_git = path.vcs({str(git_repo)!r})
            local dir_slash = path.vcs({str(git_repo) + "//"!r})
            -- Root "/" terminates cleanly without hanging
            local root_vcs = path.vcs("/")

            -- Nested git inside outer jj must return git (not outer jj!)
            local nested = path.vcs({str(inner_file)!r})

            -- Colocated jj + git -> jj wins
            local colocated = path.vcs({str(colo_file)!r})

            -- .jj regular file ignored vs .git regular file (worktree) accepted
            local jj_regfile = path.vcs({str(jj_file_target)!r})
            local git_wt = path.vcs({str(git_wt_target)!r})

            -- Reloading core.path resets vcs_cache so fs_stat runs again
            package.loaded["core.path"] = nil
            local path2 = require("core.path")
            stat_calls = 0
            local after_reload = path2.vcs({str(g_sub)!r})
            local reload_stats = stat_calls

            vim.uv.fs_stat = orig_stat

            return {{
              rel_in_git = rel_in_git,
              nil_in_git = nil_in_git,
              empty_in_git = empty_in_git,
              cached_git = cached_git,
              positive_cache_stats = positive_cache_stats,
              rel_in_plain = rel_in_plain,
              nil_in_plain = nil_in_plain,
              cached_plain = cached_plain,
              negative_cache_stats = negative_cache_stats,
              dir_git = dir_git,
              dir_slash = dir_slash,
              root_vcs = root_vcs,
              nested = nested,
              colocated = colocated,
              jj_regfile = jj_regfile,
              git_wt = git_wt,
              after_reload = after_reload,
              reload_stats = reload_stats,
            }}
            """
        )
        d = res.data
        expected_git = {"root": str(git_repo), "kind": "git"}
        self.assertEqual(d["rel_in_git"], expected_git)
        self.assertEqual(d["nil_in_git"], expected_git)
        self.assertEqual(d["empty_in_git"], expected_git)
        self.assertEqual(d["cached_git"], expected_git)
        self.assertEqual(d["positive_cache_stats"], 0)
        self.assertIsNone(d.get("rel_in_plain"))
        self.assertIsNone(d.get("nil_in_plain"))
        self.assertIsNone(d.get("cached_plain"))
        self.assertEqual(d["negative_cache_stats"], 0)
        self.assertEqual(d["dir_git"], expected_git)
        self.assertEqual(d["dir_slash"], expected_git)
        self.assertIsNone(d.get("root_vcs"))
        self.assertEqual(d["nested"], {"root": str(inner_git), "kind": "git"})
        self.assertEqual(d["colocated"], {"root": str(colo), "kind": "jj"})
        self.assertIsNone(d.get("jj_regfile"))
        self.assertEqual(d["git_wt"], {"root": str(git_wt_dir), "kind": "git"})
        self.assertEqual(d["after_reload"], expected_git)
        self.assertGreater(d["reload_stats"], 0)


if __name__ == "__main__":
    unittest.main()
