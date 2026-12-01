"""Shared setup for every step: the Scalekit client, the connection name, and the demo user."""

import os
import sys
from functools import lru_cache

from dotenv import load_dotenv
from scalekit import ScalekitClient

load_dotenv()

# Must match the connection name in the Scalekit dashboard (AgentKit > Connections) exactly.
# This is the single most common integration error.
CONNECTION_NAME = os.getenv("CONTEXTDEV_CONNECTION_NAME", "contextdevmcp")

# Your app's ID for the end user. Scalekit keys the connected account (and its tokens) on it.
# The terminal scripts use this one fixed ID; the web app gives each visitor their own.
USER_ID = os.getenv("DEMO_USER_ID", "user_123")

# Which tools the agent may use is NOT decided in code. It is a Scalekit "Virtual MCP server"
# (an MCP config) with this name, created once by setup_mcp_config.py; change it by re-running that script.
MCP_CONFIG_NAME = os.getenv("MCP_CONFIG_NAME", "contextdev-research-agent")

def check_env(*names):
    """Exit with a clear message if any of the named .env values is missing or still a placeholder."""
    placeholders = ("your-env", "skc_...", "sk-ant-...")
    missing = [
        n for n in names
        if not os.getenv(n) or any(p in os.getenv(n, "") for p in placeholders) or os.getenv(n) == "..."
    ]
    if missing:
        sys.exit(f"Missing or unfilled in .env: {', '.join(missing)}. Copy .env.example to .env and fill it in.")


@lru_cache(maxsize=1)
def get_actions():
    """Return the AgentKit actions client, or exit with a clear message if .env is incomplete."""
    check_env("SCALEKIT_ENVIRONMENT_URL", "SCALEKIT_CLIENT_ID", "SCALEKIT_CLIENT_SECRET")
    client = ScalekitClient(
        env_url=os.getenv("SCALEKIT_ENVIRONMENT_URL"),
        client_id=os.getenv("SCALEKIT_CLIENT_ID"),
        client_secret=os.getenv("SCALEKIT_CLIENT_SECRET"),
    )
    return client.actions
