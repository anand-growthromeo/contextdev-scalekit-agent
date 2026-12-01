"""Local web app: connect your Context.dev account and chat with the research agent.

    python app/server.py        # then open http://localhost:8000

Runs on your own machine with your own .env, so your Anthropic key never leaves it.
Each browser gets its own random user ID, so each visitor connects their own Context.dev account.
"""

import json
import os
import re
import threading
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from agent import ResearchAgent
from common import CONNECTION_NAME, check_env, get_actions

check_env("SCALEKIT_ENVIRONMENT_URL", "SCALEKIT_CLIENT_ID", "SCALEKIT_CLIENT_SECRET", "ANTHROPIC_API_KEY")

app = FastAPI(title="Context.dev research agent")
INDEX = Path(__file__).parent / "static" / "index.html"
USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

agents: dict[str, ResearchAgent] = {}
locks: dict[str, threading.Lock] = {}


def user_id_from(header: str | None) -> str:
    if not header or not USER_ID_RE.match(header):
        raise HTTPException(400, "Missing or invalid X-User-Id header")
    return header


def agent_for(user_id: str) -> ResearchAgent:
    if user_id not in agents:
        agents[user_id] = ResearchAgent(user_id)
        locks[user_id] = threading.Lock()
    return agents[user_id]


def account_status(user_id: str) -> str:
    account = get_actions().get_or_create_connected_account(
        connection_name=CONNECTION_NAME, identifier=user_id
    ).connected_account
    return account.status


class ChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


@app.get("/")
def index():
    return FileResponse(INDEX)


@app.get("/api/status")
def status(x_user_id: str | None = Header(None)):
    return {"status": account_status(user_id_from(x_user_id))}


@app.get("/api/whoami")
def whoami(x_user_id: str | None = Header(None)):
    """The tool names Scalekit exposes to this user (no Context.dev call, no credits)."""
    return agent_for(user_id_from(x_user_id)).describe()


@app.post("/api/connect")
def connect(x_user_id: str | None = Header(None)):
    """Return the one-time Context.dev authorization link for this visitor (or ACTIVE if already done)."""
    user_id = user_id_from(x_user_id)
    current = account_status(user_id)
    if current == "ACTIVE":
        return {"status": current, "link": None}
    link = get_actions().get_authorization_link(connection_name=CONNECTION_NAME, identifier=user_id)
    return {"status": current, "link": link.link}


@app.post("/api/chat")
def chat(body: ChatBody, x_user_id: str | None = Header(None)):
    user_id = user_id_from(x_user_id)
    agent = agent_for(user_id)

    def stream():
        if not locks[user_id].acquire(blocking=False):
            yield f"data: {json.dumps({'type': 'error', 'message': 'Still working on your previous message.'})}\n\n"
            return
        try:
            for event in agent.ask(body.message):
                yield f"data: {json.dumps(event, default=str)}\n\n"
        finally:
            locks[user_id].release()

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.post("/api/reset")
def reset(x_user_id: str | None = Header(None)):
    agent_for(user_id_from(x_user_id)).reset()
    return {"ok": True}


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    # 127.0.0.1 keeps it private to your machine. Do not expose it publicly: it spends your Anthropic key.
    uvicorn.run(app, host="127.0.0.1", port=port)
