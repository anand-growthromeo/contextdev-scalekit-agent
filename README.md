# GTM research agent: scoped tool access with Scalekit and Context.dev

> **This is a demo, not a product.** It exists to show one thing clearly: how an agent's tool access is scoped with a Scalekit Virtual MCP server, per user, with every call attributed. It runs on your machine with your own keys. See [What this demo leaves out](#what-this-demo-leaves-out) before building on it.

A Claude agent for go-to-market research. You describe the accounts you want ("US startups that raised a seed or Series A in the last 3 months and build AI agents"), and it returns a table of companies with funding details, the founders or CEOs with LinkedIn URLs, and recent signals such as announcements and open roles. The data comes from Context.dev.

What the demo shows:

- **Each user connects their own Context.dev account.** Scalekit stores the token. The app never sees it.
- **The agent can use 7 of Context.dev's 51 tools.** The list lives in a Scalekit Virtual MCP server, not in the agent's code.
- **A call outside those 7 is refused by Scalekit.** Ask the agent to "set up a monitor" and watch the call come back as `unknown tool`.
- **Every tool call is attributed to a user** in Scalekit's tool call logs.

## How it fits together

```
Browser ──► app/server.py ──► app/agent.py ──► Claude (picks a tool)
                                   │
                                   ▼
                     Scalekit Virtual MCP server      one URL, 7 tools
                     (session token for this user)
                                   │
                                   ▼
                     Context.dev, called with that user's own token
```

| Handled by Scalekit | Handled by this app |
|---|---|
| The Context.dev OAuth flow and the authorization link | Asking the user who they are and sending their ID |
| Storing and refreshing each user's token | Minting a session token per user before each run |
| Which tools the agent can see and call | The Claude tool-use loop |
| Running each tool call as that user | Credit guardrails (budget and result quality) |
| Tool call logs with the user's identifier | The chat page and the saved Markdown files |

## Prerequisites

- Python 3.11+
- A Scalekit account
- A Context.dev account (two if you want to see two users side by side)
- An Anthropic API key

## Setup

### 1. Create the connection in Scalekit

1. In the Scalekit dashboard, go to **AgentKit > Connections** and click **Add connection**. Pick **Context.dev MCP**.
2. Keep the name `contextdevmcp`. Scalekit provides the OAuth credentials for this connector, so you do not register an OAuth app.
3. Open **Developers > Settings > API Credentials**. Copy the **Environment URL** and **Client ID**, then generate a client secret. The secret is shown once.

> The connection name in the dashboard must match `CONTEXTDEV_CONNECTION_NAME` in `.env` exactly. A mismatch is the most common integration error.

### 2. Install and configure

```bash
git clone https://github.com/nishantchoudhary-sketch/contextdev-scalekit-agent.git
cd contextdev-scalekit-agent
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # then fill in the values
```

`.env` is gitignored. Never commit it.

### 3. Connect one user

Scalekit lists a connection's tools for a connected user, so connect the demo user first:

```bash
python examples/step1_connect_user.py
```

It prints an authorization link. Open it, sign in to Context.dev, approve, and press Enter. The account status becomes `ACTIVE`.

### 4. Choose the agent's tools (stored in Scalekit)

```bash
python admin/setup_mcp_config.py
```

It shows the 7 recommended tools from [`mcp_tools.txt`](mcp_tools.txt), each with Scalekit's read-only / write / destructive label, then asks:

```
[1] Use the recommended tools (default)
[2] Browse all 51 tools and pick my own
[3] Read-only tools only
```

After you confirm, it creates a Virtual MCP server named `contextdev-research-agent` in your Scalekit environment. Skip the menu with `--recommended`, `--read-only` or `--tools a,b,c`, and add `--yes` to skip the confirmation.

The running agent never reads `mcp_tools.txt`. It asks Scalekit for its tools and gets exactly what the Virtual MCP server exposes.

## Run it

```bash
python app/server.py
```

Open http://localhost:8000.

1. Enter a name. It becomes your user ID in Scalekit.
2. Click **Connect Context.dev**, sign in and approve. The sign-in tab closes and the chat opens.
3. Ask for accounts, people or signals. Answers come back as a table with a CSV download, then a summary.

To see two users, open the app in a second browser profile, enter a different name and connect a second Context.dev account. Then open **AgentKit > Logs** in Scalekit: each call carries the identifier of the user it ran for.

### Things to try

| Ask | What happens |
|---|---|
| "Find 10 US startups that raised a seed or Series A in the last 3 months and build AI agents. Show funding stage, amount and date, with each founder or CEO and their LinkedIn URL." | `company_search`, then `people_search`. A table of accounts and people |
| "For the first 3 companies, what have they announced recently and which roles are they hiring for?" | `web_search`. Dated signals with source links. The agent remembers the earlier answer |
| "How many Context.dev credits do I have left?" | `get_usage`. Each user sees their own balance |
| "Set up a monitor that alerts me when stripe.com/pricing changes." | The agent attempts `create_monitor`. Scalekit refuses it: the tool is not in this agent's Virtual MCP server |

### Terminal

The same agent runs without a browser, as the user in `DEMO_USER_ID`:

```bash
python examples/step2_list_scoped_tools.py   # all tools on the connection vs. what the agent gets
python examples/step3_first_tool_call.py stripe   # one direct tool call, no LLM
python examples/step4_research_agent.py "Find 5 fintech startups in New York that raised a Series A this year"
```

Every answer, from the browser or the terminal, is saved to `briefs/` as Markdown. That folder is gitignored.

## Project structure

```
app/
  server.py          Local web app (FastAPI): status, connect link, streaming chat
  agent.py           The agent: Claude tool-use loop over the Scalekit Virtual MCP server
  guardrails.py      Credit budget and result-quality check, enforced in code
  common.py          Scalekit client, connection name, config name
  static/index.html  The chat page
admin/
  setup_mcp_config.py   Writes the agent's tool list to Scalekit. Run by the developer, not by the app
examples/
  step1_connect_user.py ... step4_research_agent.py   The same flow, one step at a time, in the terminal
mcp_tools.txt        Recommended tools, read only by the admin script
briefs/              Saved answers (gitignored)
```

## Changing what the agent can do

Nothing about tool access lives in the agent's code. To allow or remove a tool, edit `mcp_tools.txt` (or pick from the full list) and re-run `python admin/setup_mcp_config.py`. The next session token picks up the change. No code change, no redeploy.

## Credit guardrails

Context.dev bills per call, so the app caps what one question can spend. `app/guardrails.py` enforces three rules in code, where the model cannot override them:

- **Budget.** One question never spends more than `MAX_CREDITS_PER_RUN` (default 300) estimated credits. The call that would cross the cap is refused, the agent writes up what it has, and the page offers a button to approve more.
- **Result quality.** After every page of search results the agent reports how many rows match your criteria. Below `MIN_YIELD` (default 30%), the run ends instead of paging further.
- **No blind paging.** A second search is refused until the previous page has been graded.

Credit figures are estimates charged before each call: company search 2 credits per page, people search 10, people enrich 20, web answers 10 or 100. Tools without a listed price count as 5.

## What this demo leaves out

This is a local demo. Before you put an agent like this in front of customers, you would add:

- **Real sign-in.** Here a visitor types a name and that becomes their user ID. In production, authenticate the user first and use your app's own stable, hard-to-guess user ID as the Scalekit identifier.
- **User verification.** Turn on Scalekit's custom user verifier so only the intended person can activate a connected account from an authorization link.
- **Separate admin credentials.** Here the app and `admin/setup_mcp_config.py` share one set of Scalekit credentials, so anyone who can read `.env` could change the tool list. Run the admin script with credentials the running app does not hold.
- **Hosting.** The server binds to `127.0.0.1` and has no authentication of its own. Do not expose it: anyone who reaches it spends your Anthropic key.
- **Persistent state.** Conversations live in server memory and are lost on restart. Store them, and trim long histories.
- **Your own data rules.** Decide how long to keep saved answers, and who can see them.
- **A real credit ledger.** The budget here is an estimate. Reconcile against the provider's usage figures.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `Missing or unfilled in .env` | `.env` not created, or a value is still a placeholder |
| `No Scalekit MCP config named ...` | Run `python admin/setup_mcp_config.py` |
| `No tools found for 'contextdevmcp'` | No connected user yet. Run `python examples/step1_connect_user.py`, and check the connection name |
| Status stays `PENDING_AUTH` | Consent not finished in the browser. Click Connect again; links expire after a few minutes |
| `ScalekitException` on `/oauth/token` | Wrong environment URL, client ID or secret |
| A tool shows ✗ in the chat | The tool returned an error. Claude receives it and can retry or move on |
| "refused by Scalekit" in the chat | The agent attempted a tool that is not in its Virtual MCP server. That is the demo working |
| Run stopped with a credit limit message | The budget guardrail did its job. Approve more in the page, or raise `MAX_CREDITS_PER_RUN` |
| Model not found | Set `ANTHROPIC_MODEL` in `.env` to a model your key can use |
