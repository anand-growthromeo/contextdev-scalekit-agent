"""Step 1: create (or reuse) the user's Context.dev connected account and authorize it once."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))  # the shared modules live in app/

from common import CONNECTION_NAME, USER_ID, get_actions

actions = get_actions()

response = actions.get_or_create_connected_account(
    connection_name=CONNECTION_NAME,
    identifier=USER_ID,
)
account = response.connected_account
print(f"Connected account {account.id} for {USER_ID}: {account.status}")

if account.status != "ACTIVE":
    link = actions.get_authorization_link(
        connection_name=CONNECTION_NAME,
        identifier=USER_ID,
    )
    print("\nOpen this link and sign in to Context.dev:\n")
    print(link.link)
    input("\nPress Enter after you have authorized...")

    # Fetch the account again to pick up the new status
    account = actions.get_or_create_connected_account(
        connection_name=CONNECTION_NAME,
        identifier=USER_ID,
    ).connected_account

if account.status != "ACTIVE":
    raise SystemExit(f"Context.dev is {account.status}, not ACTIVE. Authorize it and run again.")

print(f"\nContext.dev is ACTIVE for {USER_ID}. Tokens live in Scalekit's vault, not in this process.")
