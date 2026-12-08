#!/usr/bin/env bash
# Compatibility shim for pane-border agent label polling; delegates to
# scripts/agent_status.sh --refresh-labels.
# Path: scripts/status_agents.sh
conf_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
exec bash "$conf_dir/scripts/agent_status.sh" --refresh-labels "$@"
