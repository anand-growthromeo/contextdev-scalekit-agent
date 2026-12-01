"""Step 4: run the research agent from the terminal. The answer is also saved to briefs/.

Usage:
    python examples/step4_research_agent.py linear.app
    python examples/step4_research_agent.py "What does vercel.com charge for its Pro plan?"
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))  # the shared modules live in app/

from agent import ResearchAgent
from common import USER_ID

text = " ".join(sys.argv[1:]) or "linear.app"
agent = ResearchAgent(USER_ID)
print(f"Researching: {text}\n")

for event in agent.ask(text):
    if event["type"] == "tool":
        status = "ok" if event["ok"] else f"FAILED: {event['error']}"
        print(f"  -> {event['name']}  {status}")
    elif event["type"] == "answer":
        print("\n" + event["text"])
        print(f"\nSaved to {event['file']}")
        if event["stop_reason"] != "end_turn":
            print(f"(Stopped early: {event['stop_reason']})")
    elif event["type"] == "error":
        sys.exit(f"\nError: {event['message']}")
