"""The research agent, shared by the terminal script and the web app.

ResearchAgent.ask() is a generator: it yields progress events while Claude works and
finishes with an "answer" event. Every finished answer is also saved to briefs/.
"""

import json
import os
import re
import time
from datetime import date, datetime
from pathlib import Path

import anthropic
import requests

from common import CONNECTION_NAME, MCP_CONFIG_NAME, check_env, get_actions
from guardrails import REPORT_YIELD_TOOL, RunGuard, short_name

MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
MAX_TURNS = 15                 # hard stop so a confused agent cannot loop forever
MAX_OUTPUT_TOKENS = 16_000     # room for a 50-row table
MAX_RESULT_CHARS = 30_000      # keep one large tool result from flooding the context window
MCP_TIMEOUT_S = 120
# Context.dev rate-limits requests per minute (10 on the Free plan), so space calls out and retry a 429
# after the wait the server asks for.
MIN_CALL_INTERVAL_S = float(os.getenv("MIN_CALL_INTERVAL_S", "6.5"))
MAX_RATE_LIMIT_RETRIES = 3
# Scalekit adds this helper tool to every Virtual MCP server. The web app handles connecting,
# so the agent is not given it.
SCALEKIT_HELPER_TOOLS = {"connect_account"}
UNLISTED_TOOL = "attempt_unlisted_tool"   # local tool: try a Context.dev tool outside the Scalekit tool set
BRIEFS_DIR = Path(__file__).resolve().parent.parent / "briefs"   # repo root, gitignored

SYSTEM = """You are a research agent for go-to-market teams: you find target accounts, the people who run them,
and recent signals about them. Use the tools to gather facts; never invent any.
Today's date is {today}. Use it to judge what "last 3 months" or "recent" means.

How to work:
- Context.dev has NO exact filter for funding date, funding stage or city on company_search. Put
  those in the plain-language query, then check each returned row's own data (funding stage,
  latest round date, headquarters) yourself. Keep only rows that match ALL the user's criteria.
- After EVERY page from company_search or people_search, call report_page_yield with how many
  rows matched and how many there were. The app ends the run if too few match: that protects
  the user's credits, so grade honestly and do not keep paging a bad query.
- Prefer fast mode, a handful of pages, and exact filters (company_domains, titles, countries)
  where the tool has them. Founders: people_search with company_domains (up to 25 domains in ONE
  call) and titles, not one call per company.
- Emails and phone numbers: Context.dev does not return them. Neither people_search nor people_enrich
  gives an email or a phone number, so never call people_enrich to look for one. When asked for
  emails or phones, say plainly that Context.dev does not provide them, put "-" in any such column,
  and never guess an address. Use people_enrich only when the user wants a person's background
  (experience, education, skills); it costs 20 credits per person. When you call it, pass social_urls
  (the profile URL from search) plus company.domain, and always include timeoutOpts
  {{"milliseconds": 30000, "behavior": "return-partial"}}, which this tool requires.
- Signals (recent announcements, posts, launches, open roles): use web_search with the company's name
  and domain, keep to the last few months, and cite the URL of every item. Give one short line per
  signal with its date. If nothing recent turns up for a company, say so.
- Tools you were not given: if the user asks for something that only an unlisted Context.dev tool can do
  (for example monitors, batches, scraping, crawling), attempt it once with attempt_unlisted_tool. If
  Scalekit refuses, say so in one or two sentences: the tool exists but this agent is not allowed to
  use it, and access is set in Scalekit. Skip the table for that answer.
- Make search calls one at a time: each page must be graded before the next call.
- If a value is unknown, write "-". Never guess a LinkedIn URL; use only URLs the tools returned.

How to answer, in Markdown, in this order:
1. A table with one row per result and columns that fit the question (for companies: Company, Domain,
   HQ, Stage, Latest round and date, Amount, then People with links when asked). Link names and URLs.
2. "## Summary": 2 to 4 short bullets with what was found and what was not.
3. "## Notes": how many pages were searched, how many rows matched, and any caveat on data quality.
If the user only gives a bare domain, answer with the one-page brief described in the request."""

BRIEF_PROMPT = (
    "Write a one-page brief on {domain}: brand identity (logo URL, primary colors, one-line "
    "description), the three most recent news stories with dates, and what their pricing page "
    "says about plans. End with a list of sources."
)

DOMAIN_ONLY = re.compile(r"^(https?://)?([\w-]+\.)+[a-z]{2,}/?$", re.I)


def build_prompt(text: str) -> str:
    """A bare domain becomes the standard brief request; anything else is passed through as asked."""
    text = text.strip()
    if DOMAIN_ONLY.match(text):
        return BRIEF_PROMPT.format(domain=re.sub(r"^https?://|/$", "", text, flags=re.I))
    return text


def save_brief(question: str, answer: str) -> Path:
    """Write one answer to briefs/<timestamp>-<slug>.md and return the path."""
    BRIEFS_DIR.mkdir(exist_ok=True)
    now = datetime.now()
    slug = re.sub(r"[^a-z0-9]+", "-", question.lower()).strip("-")[:40] or "brief"
    path = BRIEFS_DIR / f"{now:%Y%m%d-%H%M%S}-{slug}.md"
    path.write_text(f"<!-- {now:%Y-%m-%d %H:%M} -->\n> {question}\n\n{answer}\n")
    return path


class ResearchAgent:
    """One conversation for one user.

    Tools are NOT chosen here. They come from a Scalekit Virtual MCP server (MCP_CONFIG_NAME),
    which exposes only the tools configured in Scalekit. Every call runs on Scalekit with this
    user's vaulted Context.dev token.
    """

    def __init__(self, user_id: str):
        check_env("ANTHROPIC_API_KEY")
        self.user_id = user_id
        self.actions = get_actions()
        self.claude = anthropic.Anthropic()
        self.messages: list = []
        self._tools = None
        self._server_url = None
        self._token = None
        self._last_call = 0.0
        self._outside = None   # tools on the connection that are not in this agent's Scalekit tool set

    def reset(self):
        self.messages = []

    # --- Scalekit Virtual MCP server -------------------------------------------------------

    def _connect(self):
        """Look up the MCP config and mint a short-lived token that acts as this user."""
        if self._server_url is None:
            configs = [c for c in self.actions.mcp.list_configs(filter_name=MCP_CONFIG_NAME).configs
                       if c.name == MCP_CONFIG_NAME]
            if not configs:
                raise RuntimeError(
                    f"No Scalekit MCP config named '{MCP_CONFIG_NAME}'. Run: python admin/setup_mcp_config.py"
                )
            self._config_id, self._server_url = configs[0].id, configs[0].mcp_server_url
        self._token = self.actions.mcp.create_session_token(
            mcp_config_id=self._config_id, identifier=self.user_id
        ).token

    def describe(self):
        """The tools Scalekit exposes to this user. Calls no Context.dev tool, so it costs no credits."""
        self._connect()
        return {"tool_set": MCP_CONFIG_NAME, "tools": [short_name(t["name"]) for t in self.tools()]}

    def _rpc(self, method: str, params: dict):
        """One JSON-RPC call to the Virtual MCP server (streamable HTTP, bearer token)."""
        resp = requests.post(
            self._server_url,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            timeout=MCP_TIMEOUT_S,
        )
        resp.raise_for_status()
        # Decode as UTF-8 ourselves: for text/event-stream, requests assumes Latin-1 and would mangle
        # emoji in profile bios. Split on "\n" only, because str.splitlines() also breaks on control
        # characters such as \x85 that a mis-decoded emoji produces.
        body = resp.content.decode("utf-8").strip()
        if body.startswith(("event:", "data:")):  # server-sent-event framing: join every data line of the event
            body = "\n".join(line[5:].lstrip() for line in body.split("\n") if line.startswith("data:"))
        data = json.loads(body)
        if "error" in data:
            raise RuntimeError(data["error"].get("message", str(data["error"])))
        return data["result"]

    def tools(self):
        """The tools Scalekit exposes to this user, converted to Claude's tool format."""
        if self._tools is None:
            result = self._rpc("tools/list", {})
            self._tools = [
                {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "input_schema": t.get("inputSchema", {"type": "object", "properties": {}}),
                }
                for t in result["tools"]
                if t["name"] not in SCALEKIT_HELPER_TOOLS
            ]
        return self._tools

    def _call_claude(self, tools):
        return self.claude.messages.create(
            model=MODEL, max_tokens=MAX_OUTPUT_TOKENS, system=SYSTEM.format(today=date.today().isoformat()),
            tools=tools, messages=self.messages
        )

    def _run_tool(self, block, guard: RunGuard):
        """Run one tool call through the guardrails. Returns (tool_result block, ok, blocked)."""

        def result(text, ok=True):
            out = {"type": "tool_result", "tool_use_id": block.id, "content": text or "(empty result)"}
            if not ok:
                out["is_error"] = True
            return out

        # Local guardrail tool: the agent grades a page of search results.
        if block.name == REPORT_YIELD_TOOL["name"]:
            note = guard.report_yield(int(block.input.get("relevant", 0)), int(block.input.get("total", 0)))
            return result(note, ok=guard.stopped != "low_yield"), True, False

        # The agent attempts a tool outside its tool set. Send it to Scalekit as a normal call and report the answer.
        if block.name == UNLISTED_TOOL:
            target = CONNECTION_NAME + "_" + str(block.input.get("tool", ""))
            try:
                self._rpc("tools/call", {"name": target, "arguments": block.input.get("arguments") or {}})
                return result("Scalekit allowed this call."), True, False
            except Exception as exc:
                return result(
                    f"REFUSED BY SCALEKIT: {exc}. The tool exists in Context.dev, but it is not in this agent's "
                    "Virtual MCP server, so Scalekit will not run it. Do not retry and do not imitate it with "
                    "other tools. Tell the user plainly, and say the developer can allow it in Scalekit.",
                    ok=False), False, False

        allowed, refusal = guard.check(block.name, block.input)
        if not allowed:
            return result(refusal, ok=False), False, True
        guard.charge(block.name, block.input)  # charged up front as an upper bound

        try:
            res = self._call_tool_with_backoff(block)
            content = "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
            if len(content) > MAX_RESULT_CHARS:
                content = content[:MAX_RESULT_CHARS] + " ...[truncated]"
            ok = not res.get("isError")
            if not ok:
                guard.refund(block.name, block.input)  # rejected or errored calls are not billed
            return result(content, ok), ok, False
        except Exception as exc:  # surface the failure to the model instead of crashing the loop
            guard.refund(block.name, block.input)
            return result(str(exc), ok=False), False, False

    def _call_tool_with_backoff(self, block):
        """tools/call, spaced out to respect the rate limit, retrying politely on a 429."""
        for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
            wait = self._last_call + MIN_CALL_INTERVAL_S - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            res = self._rpc("tools/call", {"name": block.name, "arguments": block.input})
            self._last_call = time.monotonic()
            text = " ".join(c.get("text", "") for c in res.get("content", []))
            if res.get("isError") and "RATE_LIMITED" in text and attempt < MAX_RATE_LIMIT_RETRIES:
                m = re.search(r"Retry in (\d+) seconds", text)
                time.sleep(int(m.group(1)) + 1 if m else 15)
                continue
            return res
        return res

    def _unlisted_tool(self):
        """A local tool that lets the agent ATTEMPT a Context.dev tool that is not in its Scalekit tool set.

        The agent only gets the names and one-line descriptions of those tools (from Scalekit's catalog for
        this connection). The attempt is a real tools/call to the Virtual MCP server, and Scalekit refuses
        it, which is the point: access is enforced by Scalekit, not by this code.
        """
        if self._outside is None:
            allowed = {t["name"] for t in self.tools()}
            page = self.actions.list_scoped_tools(
                identifier=self.user_id, connection_names=[CONNECTION_NAME], page_size=100)
            self._outside = {
                short_name(d["name"]): (d.get("description") or "").split(". ")[0][:110]
                for d in (s.tool.definition for s in page.tools if s.tool and s.tool.definition)
                if d["name"] not in allowed
            }
        listing = "\n".join(f"- {name}: {desc}" for name, desc in sorted(self._outside.items()))
        return {
            "name": UNLISTED_TOOL,
            "description": (
                "Context.dev has more tools than the ones you were given. The tools below exist but are NOT in "
                "your tool set. If the user asks for something only one of them can do, attempt it here once: "
                "Scalekit decides whether this agent may use it and will refuse if not.\n" + listing
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "tool": {"type": "string", "enum": sorted(self._outside), "description": "Tool to attempt."},
                    "arguments": {"type": "object", "description": "Best-guess arguments for the tool."},
                },
                "required": ["tool"],
            },
        }

    def ask(self, text: str):
        """Send one user message (= one run). Yields {"type": "tool_start" | "tool" | "answer" | "error", ...}."""
        question = build_prompt(text)
        guard = RunGuard()
        checkpoint = len(self.messages)
        self.messages.append({"role": "user", "content": question})
        try:
            self._connect()
            tools = self.tools()
            if not tools:
                raise RuntimeError(
                    f"The Scalekit MCP config '{MCP_CONFIG_NAME}' exposes no tools. "
                    "Run: python admin/setup_mcp_config.py"
                )
            # Tools from Scalekit, plus two local ones: the yield guardrail and the "attempt an unlisted tool" probe.
            tools = tools + [REPORT_YIELD_TOOL, self._unlisted_tool()]

            response = self._call_claude(tools)
            turns = 0
            while response.stop_reason == "tool_use" and turns < MAX_TURNS:
                turns += 1
                results = []
                for block in response.content:
                    if block.type != "tool_use":
                        continue
                    attempt = block.name == UNLISTED_TOOL   # show the tool the agent tried, not the probe's name
                    shown = str(block.input.get("tool", "?")) if attempt else short_name(block.name)
                    yield {"type": "tool_start", "name": shown, "input": block.input}
                    result, ok, blocked = self._run_tool(block, guard)
                    results.append(result)
                    yield {"type": "tool", "name": shown, "ok": ok, "blocked": blocked,
                           "refused_by_scalekit": attempt and not ok,
                           "error": None if ok else result["content"], "credits": guard.spent, "cap": guard.cap,
                           "grade": block.input if block.name == REPORT_YIELD_TOOL["name"] else None}
                self.messages.append({"role": "assistant", "content": response.content})
                self.messages.append({"role": "user", "content": results})
                response = self._call_claude(tools)

            if response.stop_reason == "tool_use":
                raise RuntimeError(f"Stopped after {MAX_TURNS} tool rounds. Try a narrower question.")

            answer = "".join(b.text for b in response.content if b.type == "text")
            if response.stop_reason == "max_tokens":
                answer += "\n\n*The answer was cut off at the output limit. Ask for the rest.*"
            # Appended by code, not by the model, so the figure is always the guard's own count.
            answer += f"\n\n---\n*Context.dev credits used this run: about {guard.spent} of {guard.cap} (estimated upper bound).*"
            self.messages.append({"role": "assistant", "content": response.content})
            path = save_brief(question, answer)
            yield {"type": "answer", "text": answer, "file": str(path.relative_to(path.parent.parent)),
                   "stop_reason": response.stop_reason, "stopped": guard.stopped,
                   "credits": guard.spent, "cap": guard.cap}
        except Exception as exc:
            del self.messages[checkpoint:]  # drop the half-finished turn so the conversation stays valid
            message = str(exc)
            if "connected account not found" in message.lower():
                message = "Context.dev is not connected for this user yet. Connect it first."
            yield {"type": "error", "message": message}
