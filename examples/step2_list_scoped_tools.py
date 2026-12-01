"""Step 2: compare every Context.dev tool the user could call with what the agent is allowed to see.

The allowed set is not defined in this repo. It is the Scalekit Virtual MCP server (MCP config)
created by admin/setup_mcp_config.py; re-run that script to change it.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))  # the shared modules live in app/

from common import CONNECTION_NAME, MCP_CONFIG_NAME, USER_ID, get_actions
from agent import ResearchAgent

actions = get_actions()

# Everything the connection offers this user, following pagination.
everything, page_token = [], None
while True:
    page = actions.list_scoped_tools(
        identifier=USER_ID, connection_names=[CONNECTION_NAME], page_size=100, page_token=page_token
    )
    everything.extend(page.tools)
    page_token = page.next_page_token
    if not page_token:
        break
print(f"Context.dev tools on the connection for {USER_ID}: {len(everything)}")

# What the agent actually gets: the tools exposed by the Scalekit Virtual MCP server.
try:
    agent = ResearchAgent(USER_ID)
    agent._connect()
    allowed = agent.tools()
except RuntimeError as exc:
    sys.exit(f"\n{exc}")

print(f"Tools the research agent sees through MCP config '{MCP_CONFIG_NAME}': {len(allowed)}\n")
for tool in allowed:
    print(f"  {tool['name']}\n      {tool['description'].split('. ')[0]}")
print("\nTo change this list, run: python admin/setup_mcp_config.py")
