"""Credit guardrails for one agent run, enforced in code (the model cannot override them).

Context.dev bills per call, and the search tools have no exact filter for things like funding
date, so a vague query can page through thousands of irrelevant rows. Three rules stop that:

1. BUDGET     One run never spends more than MAX_CREDITS_PER_RUN estimated credits. The call that
              would cross the cap is refused, and the user is asked to approve more.
2. YIELD      After every page of search results the agent must report how many rows were relevant.
              If fewer than MIN_YIELD of them were, the run is terminated: the query is a bad fit.
3. NO BLIND   A second search call is refused until the previous page's yield has been reported,
   PAGING     so the yield check cannot be skipped.

Credit costs come from the Context.dev docs. Costs are charged up front as an upper bound, because
an empty search is free but we cannot know that before the call.
"""

import os

MAX_CREDITS_PER_RUN = int(os.getenv("MAX_CREDITS_PER_RUN", "300"))
MIN_YIELD = float(os.getenv("MIN_YIELD", "0.3"))  # terminate when relevant/total is below this

# Tools whose pages the agent must grade for relevance before it may fetch more.
PAGED_SEARCH_TOOLS = {"company_search", "people_search"}

# Credits per call: (fast, ultra). Tool names are without the connection prefix.
COSTS = {
    "company_search": (2, 10),
    "people_search": (10, 50),
    "people_enrich": (20, 20),
    "web_answers": (10, 100),
    "get_usage": (0, 0),
}
# Tools not listed above. Their price is not in our table, so assume a middle value rather than 0.
DEFAULT_COST = 5

# A local tool (not a Context.dev tool): the agent calls it to grade each page of search results.
REPORT_YIELD_TOOL = {
    "name": "report_page_yield",
    "description": (
        "Call this after EVERY page returned by company_search or people_search, before fetching "
        "anything else. Count how many of the rows on that page actually match ALL of the user's "
        "criteria (location, stage, date window and so on), checking each row's own data. "
        "If too few match, the app ends the run to protect the user's credits."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "relevant": {"type": "integer", "minimum": 0, "description": "Rows that match every criterion."},
            "total": {"type": "integer", "minimum": 0, "description": "Rows on the page."},
        },
        "required": ["relevant", "total"],
    },
}


def short_name(tool_name: str) -> str:
    """'contextdevmcp_company_search' -> 'company_search'. Local tools have no prefix and pass through."""
    prefix = os.getenv("CONTEXTDEV_CONNECTION_NAME", "contextdevmcp") + "_"
    return tool_name.removeprefix(prefix)


def estimate_cost(tool_name: str, args: dict) -> int:
    """Worst-case credits for one call. The mode may sit at the top level or under 'body'."""
    name = short_name(tool_name)
    if name not in COSTS:
        return DEFAULT_COST
    mode = args.get("mode") or (args.get("body") or {}).get("mode")
    fast, ultra = COSTS[name]
    if name == "web_answers":  # Context.dev defaults this tool to ultra, so we do too
        return fast if mode == "fast" else ultra
    return ultra if mode == "ultra" else fast


class RunGuard:
    """Tracks one run's spending and decides whether the next tool call may happen."""

    def __init__(self, cap: int = MAX_CREDITS_PER_RUN, min_yield: float = MIN_YIELD):
        self.cap = cap
        self.min_yield = min_yield
        self.spent = 0
        self.awaiting_yield = False  # a search page came back and has not been graded yet
        self.stopped = None          # None, "budget" or "low_yield"

    def check(self, tool_name: str, args: dict):
        """Return (allowed, refusal_message). Call before running a Context.dev tool."""
        name = short_name(tool_name)
        if self.stopped == "low_yield":
            return False, ("BLOCKED: this run was terminated because too few results were relevant. "
                           "Make no more tool calls. Explain that the query is a poor fit and suggest "
                           "a narrower one.")
        cost = estimate_cost(tool_name, args)
        if self.awaiting_yield and name != "get_usage":
            return False, "BLOCKED: call report_page_yield for the last search page before any other tool."
        if self.spent + cost > self.cap:
            self.stopped = "budget"
            return False, (f"BLOCKED: this call would cost about {cost} credits and the run has used "
                           f"{self.spent} of its {self.cap}-credit limit. Make no more tool calls. Write the "
                           f"answer from what you have, say what is still missing, and estimate how many "
                           f"more credits finishing would need so the user can approve them.")
        return True, ""

    def charge(self, tool_name: str, args: dict):
        """Record the estimated cost of a call that ran, and require a yield report after a search."""
        self.spent += estimate_cost(tool_name, args)
        if short_name(tool_name) in PAGED_SEARCH_TOOLS:
            self.awaiting_yield = True

    def refund(self, tool_name: str, args: dict):
        """Undo the up-front charge when a call failed (rejected or errored), so failures are not billed."""
        self.spent = max(0, self.spent - estimate_cost(tool_name, args))
        if short_name(tool_name) in PAGED_SEARCH_TOOLS:
            self.awaiting_yield = False

    def report_yield(self, relevant: int, total: int) -> str:
        """Handle the agent's grade for a page. Terminates the run when the yield is too low."""
        self.awaiting_yield = False
        if total <= 0:
            return "Recorded: the page was empty."
        share = relevant / total
        if share < self.min_yield:
            self.stopped = "low_yield"
            return (f"TERMINATED: only {relevant} of {total} rows ({share:.0%}) were relevant, below the "
                    f"{self.min_yield:.0%} minimum. Make no more tool calls. Tell the user the query is a poor "
                    f"fit for this data and suggest a narrower one.")
        return f"Recorded: {relevant} of {total} relevant ({share:.0%}). You may continue."
