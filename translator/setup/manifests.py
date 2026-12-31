"""Generate native plugin/extension manifests from the single skill source (SET-21).

Produces manifests locally only; never publishes externally and never stores work/ inside plugin dirs.
"""
from __future__ import annotations

from typing import Any

PLUGIN_NAME = "bethesda-mod-translate"
PLUGIN_VERSION = "1.0.0"
PLUGIN_DESC = "Offline Russian mod translation engine and MCP server for 6 Bethesda games."


def build_claude_plugin_manifest(mcp_command: list[str]) -> dict[str, Any]:
    return {
        "name": PLUGIN_NAME,
        "version": PLUGIN_VERSION,
        "description": PLUGIN_DESC,
        "skills": ["./"],
        "mcpServers": {
            PLUGIN_NAME: {
                "command": mcp_command[0],
                "args": list(mcp_command[1:]),
            }
        },
    }


def build_gemini_extension_manifest(mcp_command: list[str]) -> dict[str, Any]:
    return {
        "name": PLUGIN_NAME,
        "version": PLUGIN_VERSION,
        "description": PLUGIN_DESC,
        "contextFileName": "SKILL.md",
        "mcpServers": {
            PLUGIN_NAME: {
                "command": mcp_command[0],
                "args": list(mcp_command[1:]),
            }
        },
    }


def build_opencode_package_entry(mcp_command: list[str], *, schema: str = "v2") -> dict[str, Any]:
    entry = {"type": "local", "command": list(mcp_command)}
    if schema == "v1":
        return {"mcp": {PLUGIN_NAME: entry}}
    return {"mcp": {"servers": {PLUGIN_NAME: entry}}}


def generate_all_manifests(mcp_command: list[str]) -> dict[str, dict[str, Any]]:
    return {
        "claude_plugin": build_claude_plugin_manifest(mcp_command),
        "gemini_extension": build_gemini_extension_manifest(mcp_command),
        "opencode_v1": build_opencode_package_entry(mcp_command, schema="v1"),
        "opencode_v2": build_opencode_package_entry(mcp_command, schema="v2"),
    }
