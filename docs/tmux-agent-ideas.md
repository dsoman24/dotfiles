# Future Ideas: tmux Agent Status & Switcher

Backlog of lightweight, agent-agnostic feature ideas building on `core/agents.conf`, `scripts/agent_status.sh`, and `scripts/agent_switcher.py`. All ideas assume the same dotfiles principles: zero external dependencies beyond tmux 3.5+ / Bash 3.2 / Python 3 stdlib, zero-fork hot paths, Solarized light/dark harmony, and clean `core/` vs layer separation.

---

## 1. Zero-Friction Navigation

### One-chord "Jump to Next Urgent Agent" (e.g. `C-a u` or `C-a !`)
- When `●` (`NEEDS ATTENTION`) or `◉` (`WAITING`) appears in the status bar chip, jump straight to the highest-priority urgent agent without opening the `C-a a` popup.
- Pressing repeatedly cycles through urgent panes (skipping the current pane if already focused on one); prints a brief tmux message (`No urgent agents`) when none need attention.
- Can be implemented as `agent_status.sh --jump-next` (reusing `--list` sorting + `--mark-seen`).

### Jump-Back Bookmark (e.g. `C-a B`)
- Record the originating pane (`@agent_prev_pane`) whenever jumping via `C-a a`, chip click, or jump-to-urgent.
- Lets you hop over to approve a permission prompt or answer a quick question and snap straight back to your editor—even across windows or sessions.

---

## 2. Ambient Status Indicators (Zero-Fork)

### Window-Tab Status Badge (`window-status-format`)
- Surface the highest-severity agent glyph (`●` red / `◉` yellow / `◐` cyan) inside each window tab in `core/statusbar.conf` alongside `Z/!/#` flags (e.g., `2 api ●-`).
- Populated into a window option (`@window_agent_badge`) during `--refresh-chip` so status-bar redraws stay zero-fork.

### Pane-Border Status Dot (`pane-border-format`)
- Show the colored status glyph next to `@agent_label` in each pane's top border (` 2 ● [Fix auth] `).
- Populated into a pane option (`@agent_status_dot`) during `--refresh-chip`, especially handy in multi-pane splits with side-by-side agents.

---

## 3. `C-a a` Popup Quality-of-Life

### Dismiss `WAITING` Without Jumping (`m`)
- Press `p` to glance at the preview, see the agent finished cleanly, and tap `m` to call `--mark-seen` (`WAITING` → `IDLE`) right from the popup without leaving your current pane.

### Scrollable Preview (`J`/`K` or `Ctrl-d`/`Ctrl-u`)
- Capture deeper pane scrollback (e.g., `-S -120`) and allow scrolling inside the preview box when a prompt, diff, or error doesn't fit in ~8 lines.

### Quick Idle Cleanup (`x` with `y/N` confirm)
- Kill a selected finished/idle agent pane directly from the switcher when sweeping up after parallel agent runs.

### Context % & Model in Preview Header
- Both `agy` and `claude` already emit `context_window.used_percentage` and `model` in `statusLine` JSON.
- Store lightweight `ctx_pct` / `model` fields in `panes/<n>.json` and render them only in the preview divider (`Preview: 2.1 (dotfiles · agy · ctx 64%)`) to keep list rows clean while flagging sessions nearing compaction.

---

## 4. Shared Helper for Custom / Work Layer Agents

### `agent_status.sh --record` (or `scripts/lib/agent_state.py`)
- Today `agy_status.sh` and `claude_status.sh` each inline the atomic JSON write, `pane_is_focused()` check, `@agent_unread` toggle, and `--refresh-chip` trigger.
- Extracting a shared core subcommand (`agent_status.sh --record <agent> <tag> <pane_id> <state> [reason]`) lets a work layer's `<work_agent>_status.sh` be ~10–15 lines of glue instead of duplicating state-machine boilerplate.

---

## 5. Away-from-Terminal Alerts

### Unfocused Desktop / Terminal Notifications (`@agent_notify`, opt-in)
- Trigger when an agent transitions to `NEEDS ATTENTION` (and optionally `WAITING`) while the terminal isn't focused.
- Support OSC 9 / OSC 777 passthrough (works locally and over SSH) or macOS native notification, with a short per-pane debounce so rapid prompts don't spam.

---

## 6. Session Continuity (`dsoman24/`)

### Smart `tmux-resurrect` Resume for Agents
- Teach `tmux-resurrect` / `tmux-continuum` in `dsoman24/` to restore `claude` (`claude -c`) and `agy` (`agy -c`) sessions cleanly after a reboot, optionally leveraging the `session_id` / `conversation_id` already tracked in `~/.local/state/tmux-agent-status/panes/`.
