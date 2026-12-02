"""ADMIN script: choose which Context.dev tools this agent may use. The choice is stored in Scalekit.

Run it once after creating the connection in Scalekit, and again whenever you want to change
what the agent can do. No user has to be connected first. It creates or updates a Scalekit "Virtual MCP server" (an MCP config) named
MCP_CONFIG_NAME. The running agent only ever sees the tools in that config, and Scalekit refuses
any other tool. The agent code lists no tools.

Where the choice comes from:
  * By default it offers the recommended tools in mcp_tools.txt, or lets you browse every tool.
  * Or skip the menu:  --recommended | --read-only | --tools a,b,c   (add --yes to skip the confirmation).

Security note: this script uses the same Scalekit credentials as the app, so in this demo anyone who
holds .env can also change the tool list. In production, run this script with admin credentials only
and give the running app a separate, narrower identity.
"""

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))  # the shared modules live in app/

from scalekit.actions.models.mcp_config import McpConfigConnectionToolMapping  # noqa: E402

from common import CONNECTION_NAME, MCP_CONFIG_NAME, get_actions  # noqa: E402

RECOMMENDED_FILE = ROOT / "mcp_tools.txt"
PREFIX = CONNECTION_NAME + "_"

parser = argparse.ArgumentParser(description="Choose the tools the agent may use (stored in Scalekit).")
parser.add_argument("--recommended", action="store_true", help=f"use the tools in {RECOMMENDED_FILE.name}")
parser.add_argument("--read-only", action="store_true", help="every tool Scalekit marks read-only")
parser.add_argument("--tools", help="comma-separated tool names, with or without the connection prefix")
parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
args = parser.parse_args()


def short(name: str) -> str:
    return name.removeprefix(PREFIX)


def kind(definition: dict) -> str:
    """Scalekit's own label for a tool, from its annotations."""
    ann = definition.get("annotations") or {}
    if ann.get("destructive_hint"):
        return "destructive"
    return "read-only" if ann.get("read_only_hint") else "write"


def load_recommended() -> list[tuple[str, str]]:
    """Read mcp_tools.txt: one `tool  # reason` per line. Returns [(short_name, reason)]."""
    if not RECOMMENDED_FILE.exists():
        return []
    out = []
    for line in RECOMMENDED_FILE.read_text().splitlines():
        body, _, reason = line.partition("#")
        if body.strip():
            out.append((body.strip(), reason.strip()))
    return out


def ask(prompt: str) -> str:
    if not sys.stdin.isatty():
        sys.exit("This needs a terminal. For a non-interactive run use --recommended, --read-only or --tools, with --yes.")
    return input(prompt).strip()


# ---- 1. Every tool Scalekit offers on this connection (no connected user needed) ----------------
actions = get_actions()
definitions, page_token = [], None
while True:
    page = actions.list_tools(connection_name=CONNECTION_NAME, page_size=100, page_token=page_token)
    definitions.extend(t.definition for t in page.tools if t.definition)
    page_token = page.next_page_token
    if not page_token:
        break
catalog = sorted(definitions, key=lambda d: d["name"])
if not catalog:
    sys.exit(f"No tools found for '{CONNECTION_NAME}'. Check that the connection exists in AgentKit > Connections "
             "and that its name matches CONTEXTDEV_CONNECTION_NAME in .env.")
by_name = {short(d["name"]): d for d in catalog}
recommended = load_recommended()
missing = [n for n, _ in recommended if n not in by_name]


# ---- 2. Decide the selection ---------------------------------------------------------------------
def show_recommended():
    print(f"\nRecommended for this demo ({len(recommended)} tools, from {RECOMMENDED_FILE.name}):\n")
    for n, why in recommended:
        label = kind(by_name[n]) if n in by_name else "NOT FOUND"
        print(f"  {n:<24} [{label}]  {why}")
    if missing:
        print(f"\n  Not offered by your connection (skipped): {', '.join(missing)}")


def browse_all() -> list[str]:
    rec = {n for n, _ in recommended}
    print(f"\nAll {len(catalog)} tools ('*' = recommended):\n")
    for i, d in enumerate(catalog, 1):
        mark = "*" if short(d["name"]) in rec else " "
        print(f"{i:>3}.{mark}[{kind(d):<11}] {short(d['name'])}")
        print(f"          {(d.get('description') or '')[:90]}")
    raw = ask("\nNumbers to allow, comma-separated (e.g. 3,7,12): ")
    try:
        return [short(catalog[int(x) - 1]["name"]) for x in re.split(r"[,\s]+", raw) if x]
    except (ValueError, IndexError):
        sys.exit("Invalid selection.")


if args.tools:
    chosen = [short(t.strip()) for t in args.tools.split(",") if t.strip()]
elif args.read_only:
    chosen = [short(d["name"]) for d in catalog if kind(d) == "read-only"]
elif args.recommended:
    chosen = [n for n, _ in recommended if n in by_name]
else:
    show_recommended()
    print("\n  [1] Use the recommended tools (default)")
    print(f"  [2] Browse all {len(catalog)} tools and pick my own")
    print("  [3] Read-only tools only")
    choice = ask("\nChoose 1, 2 or 3 [1]: ") or "1"
    if choice == "1":
        chosen = [n for n, _ in recommended if n in by_name]
    elif choice == "2":
        chosen = browse_all()
    elif choice == "3":
        chosen = [short(d["name"]) for d in catalog if kind(d) == "read-only"]
    else:
        sys.exit("Invalid choice.")

unknown = [n for n in chosen if n not in by_name]
if unknown:
    sys.exit(f"Unknown tool(s): {', '.join(unknown)}.")
if not chosen:
    sys.exit("No tools selected.")

# ---- 3. Confirm, then write to Scalekit ----------------------------------------------------------
print(f"\nThe agent will be allowed to use these {len(chosen)} tools:")
for n in chosen:
    print(f"  - {n:<24} [{kind(by_name[n])}]")
risky = [n for n in chosen if kind(by_name[n]) == "destructive"]
if risky:
    print(f"\n  Warning: Scalekit labels these destructive: {', '.join(risky)}")
if not args.yes and ask(f"\nWrite this to Scalekit as '{MCP_CONFIG_NAME}'? [y/N]: ").lower() != "y":
    sys.exit("Cancelled. Nothing was changed.")

mapping = [McpConfigConnectionToolMapping(connection_name=CONNECTION_NAME, tools=[PREFIX + n for n in chosen])]
existing = [c for c in actions.mcp.list_configs(filter_name=MCP_CONFIG_NAME).configs if c.name == MCP_CONFIG_NAME]
if existing:
    actions.mcp.update_config(config_id=existing[0].id, connection_tool_mappings=mapping)
    config, verb = existing[0], "Updated"
else:
    config = actions.mcp.create_config(
        name=MCP_CONFIG_NAME,
        description="Tools the Context.dev research agent may use",
        connection_tool_mappings=mapping,
    ).config
    verb = "Created"

print(f"\n{verb} config '{MCP_CONFIG_NAME}' ({config.id}).")
print(f"MCP server URL: {config.mcp_server_url}")
print("The agent now sees only these tools. Re-run this script any time to change them.")
