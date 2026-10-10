# Expense Tracker MCP

A personal expense tracker built as an [MCP](https://modelcontextprotocol.io) server with
[FastMCP](https://gofastmcp.com) and SQLite. An AI client such as Claude can add, list,
update and summarize expenses and income (credits) through tools.

There are two versions of the server:

| File | Use | Transport | Database |
| --- | --- | --- | --- |
| `expense_tracker.py` | Local use, one user (for example Claude Desktop) | stdio | `expenses.db` |
| `expense_tracker_remote.py` | Hosted on your own PC, reachable from a phone | HTTP at `/mcp` | `expenses_remote.db` |

## What the remote version adds

- **Async database access** with `aiosqlite`, so one slow request does not block the others.
- **GitHub sign-in (OAuth)** through FastMCP's `GitHubProvider`.
- **Allowed-users list.** Only the GitHub logins in `ALLOWED_USERS` can use the server.
- **Separate data per user.** Every row has a `user_id` taken from the verified login, never
  from tool arguments. Update and delete only work on the caller's own rows.
- **Fails closed.** The server refuses to start if no authentication is configured.

## Tools

`add_expense`, `list_expenses`, `update_expense`, `delete_expense`, `summarize`,
`add_credit`, `list_credits`, `update_credit`, `delete_credit`, `report`, `whoami`

Resources: `expense://categories` and `expense://credit_sources`
(the values come from `categories.json` and `credit_sources.json`).

## Setup (remote version)

Requirements: Python 3.13+, [uv](https://docs.astral.sh/uv/), a GitHub account,
and [Tailscale](https://tailscale.com) with Funnel enabled.

1. Install the dependencies:

   ```powershell
   uv sync
   ```

2. Create a GitHub OAuth App (GitHub → Settings → Developer settings → OAuth Apps).
   Set the callback URL to `https://<your-device>.<your-tailnet>.ts.net/auth/callback`.

3. Generate a signing key and keep it private:

   ```powershell
   uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

4. Set the environment variables. Never commit these values.

   | Variable | Meaning |
   | --- | --- |
   | `GITHUB_CLIENT_ID` | From the GitHub OAuth App |
   | `GITHUB_CLIENT_SECRET` | From the GitHub OAuth App |
   | `BASE_URL` | Your public URL, `https://<your-device>.<your-tailnet>.ts.net` |
   | `JWT_SIGNING_KEY` | The key from step 3. Keep it the same between restarts. |
   | `ALLOWED_USERS` | Comma-separated GitHub logins that may use the server |
   | `EXPENSE_DB_PATH` | Optional. Path of the SQLite file |
   | `HOST`, `PORT` | Optional. Default is `127.0.0.1` and `8000` |

5. Start the server and publish it:

   ```powershell
   uv run expense_tracker_remote.py
   tailscale funnel --bg 8000
   ```

6. In Claude, add a custom connector with the URL `https://<your-device>.<your-tailnet>.ts.net/mcp`
   and sign in with GitHub.

### Start automatically on Windows

`start_server.ps1` starts the server and writes a log to `%LOCALAPPDATA%\ExpenseTracker`.
Save the variables above as Windows user environment variables, then register a scheduled
task that runs the script at sign-in. The PC must be on and awake for the tracker to work.

## Local testing

`client_test.py` checks that two test users cannot see or change each other's data.
Start the server with `DEV_AUTH=1` (fixed test tokens, local use only) and run the script.
Never use `DEV_AUTH` on a public URL.

## Security notes

- The databases (`*.db`) hold personal data and are ignored by git.
- Keep secrets in environment variables, not in files.
- If a secret is ever exposed, create a new GitHub client secret and a new `JWT_SIGNING_KEY`.
