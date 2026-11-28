"""MCP stdio end-to-end check: launch server, initialize, list tools, call a few.

Run: python tests/mcp_e2e_check.py
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from tempfile import TemporaryDirectory
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EXPECTED_TOOLS = {
    "parse_diff", "get_profile", "diagnose_symptoms", "analyze_blackbox",
    "compare_blackbox", "recommend", "migrate_tuning", "check_config",
    "explain_param",
}


async def main() -> int:
    params = StdioServerParameters(
        command=sys.executable, args=["-B", "-m", "fpv_tune.mcp_server"])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            info = getattr(init, "server_info", None) or init.serverInfo
            print("server:", info.name, info.version)

            tools = await session.list_tools()
            names = {t.name for t in tools.tools}
            print("tools:", sorted(names))
            missing = EXPECTED_TOOLS - names
            assert not missing, f"missing tools: {missing}"

            result = await session.call_tool(
                "diagnose_symptoms", {"description": "电机烫得能煎蛋"})
            payload = json.loads(result.content[0].text)
            assert payload["ok"] and payload["matches"], payload
            print("diagnose_symptoms ->", payload["matches"][0]["display_name"])

            result = await session.call_tool("recommend", {
                "symptom_description": "翻滚之后会弹回来",
                "diff_text": ("# Betaflight / STM32F405 (EXAMPLE) 2026.6.2\n"
                              "set d_roll = 30\nset d_max_roll = 40\nset dshot_bidir = ON\n"),
            })
            payload = json.loads(result.content[0].text)
            assert "set d_max_roll = 46" in payload["cli_commands"], payload
            assert "set d_max_roll = 40" in payload["rollback_commands"], payload
            print("recommend -> reversible 2026.6 D changes")

            result = await session.call_tool(
                "explain_param", {"name": "p_roll"})
            payload = json.loads(result.content[0].text)
            assert payload["ok"] and payload["param"] == "roll_p_gain", payload
            print("explain_param p_roll ->", payload["param"], "default:",
                  payload["default_4_5"])

            result = await session.call_tool(
                "get_profile", {"frame_size_in": 5, "style": "freestyle"})
            payload = json.loads(result.content[0].text)
            assert payload["profile_id"] == "5in-freestyle", payload
            print("get_profile ->", payload["profile_name"])

            # compare tool with the same log twice: metrics identical -> unchanged
            generator = Path(__file__).resolve().parent.parent / "scripts" / "generate_synth_log.py"
            with TemporaryDirectory(prefix="fpv-mcp-") as directory:
                sample = str(Path(directory) / "synthetic.csv")
                subprocess.run([sys.executable, "-B", str(generator), sample], check=True,
                               stdout=subprocess.DEVNULL)
                result = await session.call_tool(
                    "compare_blackbox", {"before_log_path": sample, "after_log_path": sample})
            payload = json.loads(result.content[0].text)
            assert payload["ok"] and payload["verdict"] == "unchanged", payload
            print("compare_blackbox ->", payload["verdict"])

    print("\nMCP e2e OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
