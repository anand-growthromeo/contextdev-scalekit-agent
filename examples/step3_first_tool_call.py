"""Step 3: one direct execute_tool call, no LLM, to prove the connection works end to end."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))  # the shared modules live in app/

from common import CONNECTION_NAME, USER_ID, get_actions

actions = get_actions()
query = sys.argv[1] if len(sys.argv) > 1 else "stripe"

result = actions.execute_tool(
    tool_name="contextdevmcp_brand_search",
    tool_input={"query": query},
    connection_name=CONNECTION_NAME,
    identifier=USER_ID,
)

print(f"execution_id: {result.execution_id}\n")
print(json.dumps(result.data, indent=2, default=str)[:4000])
