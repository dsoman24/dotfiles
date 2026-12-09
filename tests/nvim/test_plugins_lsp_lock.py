"""Unit tests for lazy-lock.json parity and core LSP/cmp/treesitter/telescope specs."""

from __future__ import annotations

import json
import re
import unittest

from tests.common import IsolatedEnv, NVIM_DIR
from tests.nvim.helpers import NvimRunner, requires_nvim

LOCKFILE_PATH = NVIM_DIR / "lazy-lock.json"
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")


@requires_nvim((0, 11))
class TestLazyLockParity(unittest.TestCase):
    """Prevent lock.lua: commit is nil and orphan/unpinned plugin regressions."""

    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_lock_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)

    def test_lockfile_schema_sorted_no_dupes_and_exact_spec_parity(self) -> None:
        raw = LOCKFILE_PATH.read_text(encoding="utf-8")

        def reject_dupes(pairs: list[tuple[str, object]]) -> dict[str, object]:
            out: dict[str, object] = {}
            for k, v in pairs:
                self.assertNotIn(k, out, f"Duplicate key in lazy-lock.json: {k!r}")
                out[k] = v
            return out

        lock = json.loads(raw, object_pairs_hook=reject_dupes)
        self.assertIsInstance(lock, dict)
        keys = list(lock.keys())
        self.assertEqual(keys, sorted(keys), "lazy-lock.json keys should stay alphabetically sorted")

        for name, entry in lock.items():
            self.assertIsInstance(entry, dict, f"Invalid lock entry for {name}")
            self.assertEqual(set(entry.keys()), {"branch", "commit"}, f"Unexpected keys for {name}")
            self.assertIsInstance(entry["branch"], str)
            self.assertTrue(entry["branch"].strip(), f"Empty branch for {name}")
            self.assertIsInstance(entry["commit"], str, f"Nil/non-str commit for {name}")
            self.assertRegex(entry["commit"], HEX40_RE, f"Invalid commit hash for {name}: {entry['commit']!r}")

        # Dynamically load every lua/plugins/*.lua spec inside Neovim and extract all declared repos
        res = self.runner.run_lua(
            f"""
            local plugins_dir = {str(NVIM_DIR / "lua" / "plugins")!r}

            local function collect(root_specs)
              local declared = {{}}
              local branches = {{}}

              local function record(spec)
                if type(spec) == "string" then
                  local repo = spec:match("[^/]+$") or spec
                  declared[repo] = true
                  return
                end
                if type(spec) ~= "table" then return end
                if type(spec[1]) == "string" and #spec == 1 then
                  local repo = spec.name or spec[1]:match("[^/]+$") or spec[1]
                  declared[repo] = true
                  if type(spec.branch) == "string" then
                    branches[repo] = spec.branch
                  end
                else
                  for _, item in ipairs(spec) do record(item) end
                end
                if spec.dependencies then
                  record(spec.dependencies)
                end
                if spec.specs then
                  record(spec.specs)
                end
              end

              for _, s in ipairs(root_specs) do record(s) end
              return declared, branches
            end

            local specs = {{}}
            for fname, kind in vim.fs.dir(plugins_dir) do
              if kind == "file" and fname:match("%.lua$") then
                local mod = "plugins." .. fname:gsub("%.lua$", "")
                table.insert(specs, require(mod))
              end
            end
            local declared, branches = collect(specs)

            -- Self-check: single-table dependencies = {{ "owner/repo", branch = ..., dependencies = ... }}
            local syn_decl, syn_br = collect({{
              {{
                "acme/root",
                dependencies = {{
                  "acme/single-dep",
                  branch = "dev",
                  dependencies = {{ "acme/nested-a", "acme/nested-b" }},
                }},
              }},
            }})
            return {{
              declared = declared,
              branches = branches,
              syn_decl = syn_decl,
              syn_br = syn_br,
            }}
            """
        )
        self.assertEqual(
            set(res.data["syn_decl"].keys()),
            {"root", "single-dep", "nested-a", "nested-b"},
        )
        self.assertEqual(res.data["syn_br"], {"single-dep": "dev"})

        declared = set(res.data["declared"].keys())
        branches = res.data["branches"]
        locked = set(lock.keys())

        self.assertNotIn("telescope-fzf-native.nvim", declared)
        self.assertEqual(
            locked,
            declared,
            f"lazy-lock.json mismatch! missing={sorted(declared - locked)}, orphan={sorted(locked - declared)}",
        )
        for repo, branch in branches.items():
            self.assertEqual(lock[repo]["branch"], branch, f"Branch mismatch for {repo}")


@requires_nvim((0, 11))
class TestPluginsLspAndPickers(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_plsp_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)

    def test_nvim_cmp_bigfile_guards_sources_mappings_and_cmdline(self) -> None:
        res = self.runner.run_lua(
            """
            require("core.options")
            local cap = { setup = nil, filetypes = {}, cmdlines = {}, events = {} }
            local visible = false
            local jumpable_ret = 0
            local jumpable_args = {}

            local cmp_stub = {
              PreselectMode = { None = "NONE" },
              config = {
                compare = { sort_text = "SORT_TEXT", order = "ORDER" },
                window = { bordered = function() return "BORDERED" end },
              },
              visible = function() return visible end,
              select_next_item = function() table.insert(cap.events, "next") end,
              select_prev_item = function() table.insert(cap.events, "prev") end,
              mapping = setmetatable({
                confirm = function(o) return { kind = "confirm", opts = o } end,
                complete = function() return "COMPLETE" end,
                abort = function() return "ABORT" end,
                scroll_docs = function(n) return { kind = "scroll", n = n } end,
                select_next_item = function() return "C_NEXT" end,
                select_prev_item = function() return "C_PREV" end,
              }, {
                __call = function(_, fn, modes) return { fn = fn, modes = modes } end,
              }),
              setup = setmetatable({
                filetype = function(ft, o) cap.filetypes[ft] = o end,
                cmdline = function(types, o) table.insert(cap.cmdlines, { types = types, opts = o }) end,
              }, {
                __call = function(_, o) cap.setup = o end,
              }),
            }
            package.loaded["cmp"] = cmp_stub
            package.loaded["lspkind"] = {
              cmp_format = function(o) cap.lspkind = o; return "LSPKIND_FMT" end,
            }

            local vsnip_anon = nil
            vim.fn["vsnip#anonymous"] = function(body) vsnip_anon = body end
            vim.fn["vsnip#jumpable"] = function(dir)
              table.insert(jumpable_args, dir)
              return jumpable_ret
            end
            local fed = {}
            vim.api.nvim_feedkeys = function(keys, mode, escape_ks)
              table.insert(fed, { keys = keys, mode = mode, escape_ks = escape_ks })
            end

            local spec = require("plugins.nvim-cmp")
            spec.config()

            -- Check enabled() & buffer.option.get_bufnrs on normal vs bigfile
            local buf = vim.api.nvim_get_current_buf()
            local en_norm = cap.setup.enabled()
            local bufs_norm = cap.setup.sources[5].option.get_bufnrs()
            local cmd_search_bufs_norm = cap.cmdlines[1].opts.sources[1].option.get_bufnrs()
            vim.b[buf].bigfile = true
            local en_big = cap.setup.enabled()
            local bufs_big = cap.setup.sources[5].option.get_bufnrs()
            local cmd_search_bufs_big = cap.cmdlines[1].opts.sources[1].option.get_bufnrs()
            vim.b[buf].bigfile = false

            -- Snippet expand & lspkind before clearing item.kind
            cap.setup.snippet.expand({ body = "snip_body" })
            local item = cap.lspkind.before(nil, { kind = "Function", word = "foo" })

            -- <Tab> 3-way dispatch: visible -> vsnip(1) -> fallback
            local fb_tab = 0
            local tab_fn = cap.setup.mapping["<Tab>"].fn
            visible = true
            tab_fn(function() fb_tab = fb_tab + 1 end)
            visible = false
            jumpable_ret = 1
            tab_fn(function() fb_tab = fb_tab + 1 end)
            jumpable_ret = 0
            tab_fn(function() fb_tab = fb_tab + 1 end)

            -- <S-Tab> 3-way dispatch: visible -> vsnip(-1) -> fallback
            local fb_stab = 0
            local stab_fn = cap.setup.mapping["<S-Tab>"].fn
            visible = true
            stab_fn(function() fb_stab = fb_stab + 1 end)
            visible = false
            jumpable_ret = 1
            stab_fn(function() fb_stab = fb_stab + 1 end)
            jumpable_ret = 0
            stab_fn(function() fb_stab = fb_stab + 1 end)

            local tc_next = vim.api.nvim_replace_termcodes("<Plug>(vsnip-jump-next)", true, true, true)
            local tc_prev = vim.api.nvim_replace_termcodes("<Plug>(vsnip-jump-prev)", true, true, true)

            return {
              event = spec.event,
              dep_count = #spec.dependencies,
              sources = vim.tbl_map(function(s) return s.name end, cap.setup.sources),
              buf = buf,
              en_norm = en_norm,
              en_big = en_big,
              bufs_norm = bufs_norm,
              bufs_big = bufs_big,
              cmd_search_bufs_norm = cmd_search_bufs_norm,
              cmd_search_bufs_big = cmd_search_bufs_big,
              ft_bigfile = cap.filetypes.bigfile,
              vsnip_anon = vsnip_anon,
              item = item,
              lspkind_format = cap.setup.formatting.format,
              lspkind_maxwidth = cap.lspkind.maxwidth,
              lspkind_ellipsis = cap.lspkind.ellipsis_char,
              lspkind_menu = cap.lspkind.menu,
              sorting_comparators = cap.setup.sorting.comparators,
              preselect = cap.setup.preselect,
              completeopt = cap.setup.completion.completeopt,
              window = cap.setup.window,
              experimental = cap.setup.experimental,
              events = cap.events,
              jumpable_args = jumpable_args,
              fed_count = #fed,
              fed_1_match_next = (fed[1] and fed[1].keys == tc_next) or false,
              fed_1_mode = fed[1] and fed[1].mode,
              fed_1_escape = fed[1] and fed[1].escape_ks,
              fed_2_match_prev = (fed[2] and fed[2].keys == tc_prev) or false,
              fed_2_mode = fed[2] and fed[2].mode,
              fed_2_escape = fed[2] and fed[2].escape_ks,
              fb_tab = fb_tab,
              fb_stab = fb_stab,
              tab_modes = cap.setup.mapping["<Tab>"].modes,
              stab_modes = cap.setup.mapping["<S-Tab>"].modes,
              cr_map = cap.setup.mapping["<CR>"],
              c_space_map = cap.setup.mapping["<C-Space>"],
              c_e_map = cap.setup.mapping["<C-e>"],
              c_d_map = cap.setup.mapping["<C-d>"],
              c_u_map = cap.setup.mapping["<C-u>"],
              cmdline_count = #cap.cmdlines,
              cmd_1_types = cap.cmdlines[1].types,
              cmd_1_completion = cap.cmdlines[1].opts.completion,
              cmd_1_mapping = cap.cmdlines[1].opts.mapping,
              cmd_1_sources = vim.tbl_map(function(s) return s.name end, cap.cmdlines[1].opts.sources),
              cmd_2_types = cap.cmdlines[2].types,
              cmd_2_completion = cap.cmdlines[2].opts.completion,
              cmd_2_mapping = cap.cmdlines[2].opts.mapping,
              cmd_2_sources = cap.cmdlines[2].opts.sources,
            }
            """
        )
        d = res.data
        self.assertEqual(d["event"], ["InsertEnter", "CmdlineEnter"])
        self.assertEqual(d["dep_count"], 7)
        self.assertEqual(d["sources"], ["nvim_lsp", "nvim_lua", "path", "vsnip", "buffer"])
        self.assertTrue(d["en_norm"])
        self.assertFalse(d["en_big"])
        self.assertEqual(d["bufs_norm"], [d["buf"]])
        self.assertEqual(d["bufs_big"], [])
        self.assertEqual(d["cmd_search_bufs_norm"], [d["buf"]])
        self.assertEqual(d["cmd_search_bufs_big"], [])
        self.assertEqual(d["ft_bigfile"], {"enabled": False})
        self.assertEqual(d["vsnip_anon"], "snip_body")
        self.assertEqual(d["item"], {"kind": "", "word": "foo"})
        self.assertEqual(d["lspkind_format"], "LSPKIND_FMT")
        self.assertEqual(d["lspkind_maxwidth"], 40)
        self.assertEqual(d["lspkind_ellipsis"], "...")
        self.assertEqual(
            d["lspkind_menu"],
            {
                "nvim_lsp": "[LSP]",
                "path": "[path]",
                "vsnip": "[snip]",
                "buffer": "[buffer]",
                "nvim_lua": "[API]",
            },
        )
        self.assertEqual(d["sorting_comparators"], ["SORT_TEXT", "ORDER"])
        self.assertEqual(d["preselect"], "NONE")
        self.assertEqual(d["completeopt"], "menu,menuone,noselect")
        self.assertEqual(d["window"], {"completion": "BORDERED", "documentation": "BORDERED"})
        self.assertEqual(d["experimental"], {"ghost_text": True})
        self.assertEqual(d["events"], ["next", "prev"])
        self.assertEqual(d["jumpable_args"], [1, 1, -1, -1])
        self.assertEqual(d["fed_count"], 2)
        self.assertTrue(d["fed_1_match_next"])
        self.assertEqual(d["fed_1_mode"], "")
        self.assertTrue(d["fed_1_escape"])
        self.assertTrue(d["fed_2_match_prev"])
        self.assertEqual(d["fed_2_mode"], "")
        self.assertTrue(d["fed_2_escape"])
        self.assertEqual(d["fb_tab"], 1)
        self.assertEqual(d["fb_stab"], 1)
        self.assertEqual(d["tab_modes"], ["i", "s"])
        self.assertEqual(d["stab_modes"], ["i", "s"])
        self.assertEqual(d["cr_map"], {"kind": "confirm", "opts": {"select": False}})
        self.assertEqual(d["c_space_map"], {"fn": "COMPLETE", "modes": ["i", "c"]})
        self.assertEqual(d["c_e_map"], {"fn": "ABORT", "modes": ["i", "c"]})
        self.assertEqual(d["c_d_map"], {"kind": "scroll", "n": 4})
        self.assertEqual(d["c_u_map"], {"kind": "scroll", "n": -4})

        expected_cmdline_mapping = {
            "<C-Space>": {"c": "COMPLETE"},
            "<C-e>": {"c": "ABORT"},
            "<Tab>": {"c": "C_NEXT"},
            "<S-Tab>": {"c": "C_PREV"},
        }
        self.assertEqual(d["cmdline_count"], 2)
        self.assertEqual(d["cmd_1_types"], ["/", "?"])
        self.assertEqual(d["cmd_1_completion"], {"autocomplete": False})
        self.assertEqual(d["cmd_1_mapping"], expected_cmdline_mapping)
        self.assertEqual(d["cmd_1_sources"], ["buffer"])
        self.assertEqual(d["cmd_2_types"], ":")
        self.assertEqual(d["cmd_2_completion"], {"autocomplete": False})
        self.assertEqual(d["cmd_2_mapping"], expected_cmdline_mapping)
        self.assertEqual(d["cmd_2_sources"], [{"name": "path"}])

    def test_telescope_recent_files_lspconfig_treesitter_trouble_markdown_and_lazy(self) -> None:
        in_home = self.iso.home / "sub" / "hello.lua"
        in_home.parent.mkdir(parents=True)
        in_home.write_text("", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            require("core.options")

            -- telescope.lua
            local picker_calls = {{}}
            package.loaded["telescope.actions"] = {{ delete_buffer = "DEL_BUF" }}
            package.loaded["telescope.builtin"] = {{
              find_files = function(o) table.insert(picker_calls, {{ p = "find_files", o = o == nil and "NIL" or o }}) end,
              live_grep = function(o) table.insert(picker_calls, {{ p = "live_grep", o = o == nil and "NIL" or o }}) end,
              buffers = function(o) table.insert(picker_calls, {{ p = "buffers", o = o == nil and "NIL" or o }}) end,
              help_tags = function(o) table.insert(picker_calls, {{ p = "help_tags", o = o == nil and "NIL" or o }}) end,
            }}
            local tele = require("plugins.telescope")
            local tele_opts = tele.opts()
            local keys = {{}}
            for _, k in ipairs(tele.keys) do keys[k[1]] = k[2] end

            -- <leader>fd on real file under $HOME, then unnamed, then nofile; plus ff/fg/fb/fh
            vim.cmd.edit({str(in_home)!r})
            keys["<leader>fd"]()
            vim.cmd.enew()
            keys["<leader>fd"]()
            vim.bo.buftype = "nofile"
            vim.api.nvim_buf_set_name(0, "/fake/special")
            keys["<leader>fd"]()
            keys["<leader>ff"]()
            keys["<leader>fg"]()
            keys["<leader>fb"]()
            keys["<leader>fh"]()

            -- telescope-recent-files.lua (both sibling preservation and real merge when opts.extensions == nil)
            local loaded_exts = {{}}
            local picked_recent = 0
            package.loaded["telescope"] = {{
              load_extension = function(n) table.insert(loaded_exts, n) end,
              extensions = {{ recent_files = {{ pick = function() picked_recent = picked_recent + 1 end }} }},
            }}
            local trf = require("plugins.telescope-recent-files")
            local merged = {{ extensions = {{ sibling = {{ keep = true }} }} }}
            trf.specs[1].opts(nil, merged)
            local real_merged = tele.opts()
            local real_merged_ext_was_nil = (real_merged.extensions == nil)
            trf.specs[1].opts(nil, real_merged)
            trf.config()
            trf.keys[1][2]()

            -- nvim-lspconfig.lua
            local lsp_setup_calls = 0
            package.loaded["core.lsp"] = {{ setup = function() lsp_setup_calls = lsp_setup_calls + 1 end }}
            local lspcfg = require("plugins.nvim-lspconfig")
            lspcfg.config()

            -- nvim-treesitter.lua
            local ts = require("plugins.nvim-treesitter")

            -- render-markdown.lua, trouble.lua, lazy.lua
            local rm_toggles = 0
            package.loaded["render-markdown"] = {{ toggle = function() rm_toggles = rm_toggles + 1 end }}
            local rm = require("plugins.render-markdown")
            rm.keys[1][2]()
            local tr = require("plugins.trouble")
            local lz = require("plugins.lazy")

            return {{
              tele_cmd = tele.cmd,
              tele_layout = tele_opts.defaults.layout_strategy,
              tele_path_display = tele_opts.defaults.path_display,
              tele_del_n = tele_opts.pickers.buffers.mappings.n.d,
              tele_del_i = tele_opts.pickers.buffers.mappings.i["<C-d>"],
              picker_calls = picker_calls,
              cwd = vim.fn.getcwd(),
              trf_spec_target = trf.specs[1][1],
              trf_key_lhs = trf.keys[1][1],
              trf_sibling = merged.extensions.sibling.keep,
              trf_real_ext_was_nil = real_merged_ext_was_nil,
              trf_real_recent_files = real_merged.extensions.recent_files,
              trf_real_layout = real_merged.defaults.layout_strategy,
              loaded_exts = loaded_exts,
              picked_recent = picked_recent,
              lsp_event = lspcfg.event,
              lsp_deps = lspcfg.dependencies,
              lsp_setup_calls = lsp_setup_calls,
              ts_branch = ts.branch,
              ts_lazy = ts.lazy,
              ts_has_legacy_triggers = (ts.main ~= nil or ts.event ~= nil or ts.cmd ~= nil),
              ts_build = ts.build,
              ts_opts_extend = ts.opts_extend,
              ts_opts_is_table = (type(ts.opts) == "table"),
              ts_has_config = (type(ts.config) == "function"),
              ts_parsers = ts.opts.ensure_installed,
              rm_has_no_auto_triggers = (rm.ft == nil and rm.event == nil and rm.cmd == nil),
              rm_not_eager = (rm.lazy ~= false),
              rm_key_lhs = rm.keys[1][1],
              rm_enabled = rm.opts.enabled,
              rm_toggles = rm_toggles,
              trouble_cmd = tr.cmd,
              trouble_opts_empty = (type(tr.opts) == "table" and next(tr.opts) == nil),
              trouble_keys = vim.tbl_map(function(k) return {{ k[1], k[2] }} end, tr.keys),
              lazy_tag = lz.tag,
            }}
            """
        )
        d = res.data
        # telescope.lua
        self.assertEqual(d["tele_cmd"], "Telescope")
        self.assertEqual(d["tele_layout"], "vertical")
        self.assertEqual(d["tele_path_display"], ["truncate"])
        self.assertEqual(d["tele_del_n"], "DEL_BUF")
        self.assertEqual(d["tele_del_i"], "DEL_BUF")
        calls = d["picker_calls"]
        self.assertEqual(len(calls), 7)
        self.assertEqual(calls[0]["p"], "find_files")
        self.assertEqual(
            calls[0]["o"],
            {
                "cwd": str(in_home.parent),
                "prompt_title": "Files in ~/sub",
                "hidden": True,
                "file_ignore_patterns": ["^%.git/"],
            },
        )
        self.assertEqual(calls[1]["o"]["cwd"], d["cwd"])
        self.assertEqual(calls[2]["o"]["cwd"], d["cwd"])
        self.assertEqual(
            calls[3:],
            [
                {"p": "find_files", "o": "NIL"},
                {"p": "live_grep", "o": "NIL"},
                {"p": "buffers", "o": "NIL"},
                {"p": "help_tags", "o": "NIL"},
            ],
        )

        # telescope-recent-files.lua
        self.assertEqual(d["trf_spec_target"], "nvim-telescope/telescope.nvim")
        self.assertEqual(d["trf_key_lhs"], "<leader>fr")
        self.assertTrue(d["trf_sibling"])
        self.assertTrue(d["trf_real_ext_was_nil"])
        self.assertEqual(d["trf_real_layout"], "vertical")
        self.assertEqual(
            d["trf_real_recent_files"],
            {
                "stat_files": False,
                "ignore_patterns": [
                    "/COMMIT_EDITMSG$",
                    "/MERGE_MSG$",
                    "Related_Files",
                    "^term://",
                ],
            },
        )
        self.assertEqual(d["loaded_exts"], ["recent_files"])
        self.assertEqual(d["picked_recent"], 1)

        # nvim-lspconfig.lua
        self.assertEqual(d["lsp_event"], ["BufReadPre", "BufNewFile"])
        self.assertEqual(d["lsp_deps"], ["hrsh7th/cmp-nvim-lsp"])
        self.assertEqual(d["lsp_setup_calls"], 1)

        # nvim-treesitter.lua (main branch spec contract)
        self.assertEqual(d["ts_branch"], "main")
        self.assertFalse(d["ts_lazy"])
        self.assertFalse(d["ts_has_legacy_triggers"])
        self.assertEqual(d["ts_build"], ":TSUpdate")
        self.assertEqual(d["ts_opts_extend"], ["ensure_installed"])
        self.assertTrue(d["ts_opts_is_table"])
        self.assertTrue(d["ts_has_config"])
        self.assertEqual(
            d["ts_parsers"],
            [
                "markdown",
                "markdown_inline",
                "lua",
                "vim",
                "vimdoc",
                "go",
                "python",
                "cpp",
                "c",
                "java",
                "kotlin",
                "proto",
                "bash",
                "json",
                "yaml",
            ],
        )

        # render-markdown.lua, trouble.lua, lazy.lua
        self.assertTrue(d["rm_has_no_auto_triggers"])
        self.assertTrue(d["rm_not_eager"])
        self.assertEqual(d["rm_key_lhs"], "<leader>tm")
        self.assertFalse(d["rm_enabled"])
        self.assertEqual(d["rm_toggles"], 1)
        self.assertEqual(d["trouble_cmd"], "Trouble")
        self.assertTrue(d["trouble_opts_empty"])
        self.assertEqual(
            d["trouble_keys"],
            [
                ["<leader>dw", "<cmd>Trouble diagnostics toggle<cr>"],
                ["<leader>dd", "<cmd>Trouble diagnostics toggle filter.buf=0<cr>"],
                ["<leader>dl", "<cmd>Trouble loclist toggle<cr>"],
                ["<leader>dq", "<cmd>Trouble qflist toggle<cr>"],
            ],
        )
        self.assertEqual(d["lazy_tag"], "stable")

    def test_nvim_treesitter_main_install_filetype_bigfile_and_injection(self) -> None:
        res = self.runner.run_lua(
            """
            require("core.options")
            local spec = require("plugins.nvim-treesitter")

            local setup_calls = {}
            local install_calls = {}
            local installed_list = { "lua", "markdown" }
            local install_should_error = false

            package.loaded["nvim-treesitter"] = {
              setup = function(o)
                table.insert(setup_calls, vim.deepcopy(o))
              end,
              get_installed = function()
                return installed_list
              end,
              install = function(langs)
                table.insert(install_calls, vim.deepcopy(langs))
                if install_should_error then
                  error("simulated install failure")
                end
              end,
            }

            local orig_exec = vim.fn.executable
            local has_ts_cli = 1
            vim.fn.executable = function(bin)
              if bin == "tree-sitter" then return has_ts_cli end
              return orig_exec(bin)
            end

            -- 1. Missing parsers only (deduped) + downstream extension + install_dir forwarding
            local opts1 = vim.deepcopy(spec.opts)
            opts1.install_dir = "/custom/site"
            vim.list_extend(opts1.ensure_installed, { "rust", "rust", "lua" })
            spec.config(nil, opts1)
            local setup1 = setup_calls[1]
            local install1 = install_calls[1]

            -- 2. All parsers already installed -> install() not called
            installed_list = vim.deepcopy(opts1.ensure_installed)
            local before_all = #install_calls
            spec.config(nil, opts1)
            local calls_when_all_installed = #install_calls - before_all

            -- 3. Missing tree-sitter CLI -> install() skipped cleanly
            installed_list = {}
            has_ts_cli = 0
            local before_nocli = #install_calls
            spec.config(nil, opts1)
            local calls_without_cli = #install_calls - before_nocli

            -- 4. install() error is pcall-guarded and still wires core.treesitter augroup (no dupes on reload)
            has_ts_cli = 1
            install_should_error = true
            spec.config(nil, { ensure_installed = { "zig" } })
            local ac_count = #vim.api.nvim_get_autocmds({ group = "core.treesitter", event = "FileType" })

            -- 5. FileType callback: normal buf, nofile preview buf, bigfile stop, unknown filetype pcall
            local started, stopped = {}, {}
            local orig_start, orig_stop = vim.treesitter.start, vim.treesitter.stop
            vim.treesitter.start = function(buf)
              if vim.bo[buf].filetype == "nonexistent_ft_xyz" then
                error("no parser for filetype")
              end
              table.insert(started, buf)
            end
            vim.treesitter.stop = function(buf)
              table.insert(stopped, buf)
            end

            local b_norm = vim.api.nvim_create_buf(true, false)
            vim.api.nvim_set_option_value("filetype", "lua", { buf = b_norm })

            local b_preview = vim.api.nvim_create_buf(false, true)
            vim.bo[b_preview].buftype = "nofile"
            vim.api.nvim_set_option_value("filetype", "markdown", { buf = b_preview })

            local b_big = vim.api.nvim_create_buf(true, false)
            vim.b[b_big].bigfile = true
            vim.api.nvim_set_option_value("filetype", "lua", { buf = b_big })

            local b_unknown = vim.api.nvim_create_buf(true, false)
            vim.api.nvim_set_option_value("filetype", "nonexistent_ft_xyz", { buf = b_unknown })

            vim.treesitter.start, vim.treesitter.stop = orig_start, orig_stop
            vim.fn.executable = orig_exec

            -- 6. Live native markdown + fenced lua injection smoke test (snacks.nvim diff preview path)
            local b_md = vim.api.nvim_create_buf(false, true)
            vim.bo[b_md].buftype = "nofile"
            vim.api.nvim_buf_set_lines(b_md, 0, -1, false, {
              "# Title",
              "",
              "```lua",
              "local answer = 42",
              "```",
            })
            vim.api.nvim_set_option_value("filetype", "markdown", { buf = b_md })
            local parser = vim.treesitter.get_parser(b_md, "markdown")
            parser:parse(true)
            local langs = {}
            parser:for_each_tree(function(_, ltree)
              langs[ltree:lang()] = true
            end)

            return {
              setup1 = setup1,
              install1 = install1,
              calls_when_all_installed = calls_when_all_installed,
              calls_without_cli = calls_without_cli,
              ac_count = ac_count,
              norm_started = vim.tbl_contains(started, b_norm),
              preview_started = vim.tbl_contains(started, b_preview),
              big_started = vim.tbl_contains(started, b_big),
              big_stopped = vim.tbl_contains(stopped, b_big),
              unknown_started = vim.tbl_contains(started, b_unknown),
              md_langs = langs,
            }
            """
        )
        d = res.data
        self.assertEqual(d["setup1"], {"install_dir": "/custom/site"})
        self.assertNotIn("lua", d["install1"])
        self.assertNotIn("markdown", d["install1"])
        self.assertEqual(d["install1"].count("rust"), 1)
        self.assertIn("markdown_inline", d["install1"])
        self.assertEqual(d["calls_when_all_installed"], 0)
        self.assertEqual(d["calls_without_cli"], 0)
        self.assertEqual(d["ac_count"], 1)
        self.assertTrue(d["norm_started"])
        self.assertTrue(d["preview_started"])
        self.assertFalse(d["big_started"])
        self.assertTrue(d["big_stopped"])
        self.assertFalse(d["unknown_started"])
        self.assertTrue(d["md_langs"].get("markdown"))
        self.assertTrue(d["md_langs"].get("lua"))


if __name__ == "__main__":
    unittest.main()
