"""Cross-client installer, MCP verifier, and read-only diagnostics for bethesda-mod-translate (SET-01..SET-14)."""
from __future__ import annotations

from translator.setup.bdd_check import check_all_bdds, check_bdd_status
from translator.setup.bundle import SKILL_BUNDLE_FILES, install_skill_bundle, verify_skill_bundle
from translator.setup.config_editor import BackupTransaction, update_jsonc_mcp, update_toml_mcp
from translator.setup.engine import run_doctor, run_setup
from translator.setup.probe import probe_mcp_stdio
from translator.setup.registry import ClientSpec, detect_clients, get_client_spec, list_clients
from translator.setup.runtime import RuntimeInfo, discover_runtime

__all__ = [
    "BackupTransaction",
    "ClientSpec",
    "RuntimeInfo",
    "SKILL_BUNDLE_FILES",
    "check_all_bdds",
    "check_bdd_status",
    "detect_clients",
    "discover_runtime",
    "get_client_spec",
    "install_skill_bundle",
    "list_clients",
    "probe_mcp_stdio",
    "run_doctor",
    "run_setup",
    "update_jsonc_mcp",
    "update_toml_mcp",
    "verify_skill_bundle",
]
