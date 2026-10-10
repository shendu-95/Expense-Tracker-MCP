import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime

import aiosqlite
from fastmcp import FastMCP
from fastmcp.server.auth.providers.github import GitHubProvider
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.server.dependencies import get_access_token

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Separate file from the original expenses.db, so the original data stays untouched.
DB_PATH = os.environ.get("EXPENSE_DB_PATH") or os.path.join(BASE_DIR, "expenses_remote.db")
CATEGORIES_PATH = os.path.join(BASE_DIR, "categories.json")
CREDIT_SOURCES_PATH = os.path.join(BASE_DIR, "credit_sources.json")

DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m-%d-%Y")

# SQL expressions that turn a YYYY-MM-DD date into a period label.
PERIOD_KEYS = {
    "month": "substr(date, 1, 7)",
    "quarter": "substr(date, 1, 4) || '-Q' || ((CAST(substr(date, 6, 2) AS INTEGER) + 2) / 3)",
    "year": "substr(date, 1, 4)",
}

# ---------- Authentication ----------
# The server refuses to start without authentication, so it cannot be exposed by accident.
# Real use: GitHub login (set GITHUB_CLIENT_ID and the variables listed in build_auth).
# Local testing only: set DEV_AUTH=1 to use fixed test tokens.

ALLOWED_USERS = {
    u.strip().lower()
    for u in os.environ.get("ALLOWED_USERS", "").split(",")
    if u.strip()
}


def _need(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def build_auth():
    if os.environ.get("GITHUB_CLIENT_ID"):
        if not ALLOWED_USERS:
            raise RuntimeError(
                "Set ALLOWED_USERS to a comma-separated list of GitHub logins "
                "that may use this server."
            )
        return GitHubProvider(
            client_id=_need("GITHUB_CLIENT_ID"),
            client_secret=_need("GITHUB_CLIENT_SECRET"),
            base_url=_need("BASE_URL"),
            jwt_signing_key=_need("JWT_SIGNING_KEY"),
        )
    if os.environ.get("DEV_AUTH") == "1":
        # DEVELOPMENT ONLY. Static tokens are stored in plain text.
        return StaticTokenVerifier(
            tokens={
                "dev-alice-token": {"client_id": "alice", "scopes": ["read:data"]},
                "dev-bob-token": {"client_id": "bob", "scopes": ["read:data"]},
            },
            required_scopes=["read:data"],
        )
    raise RuntimeError(
        "No authentication configured. Set GITHUB_CLIENT_ID (real use) "
        "or DEV_AUTH=1 (local testing only)."
    )


mcp = FastMCP("ExpenseTracker", auth=build_auth())


# ---------- Helpers ----------

def current_user() -> str:
    """Return the verified identity of the caller. Never take it from tool arguments."""
    token = get_access_token()
    if token is None:
        raise PermissionError("Not authenticated.")
    claims = token.claims or {}
    user = claims.get("login") or token.client_id  # GitHub login, or test-token name
    if not user:
        raise PermissionError("Not authenticated.")
    user = str(user).lower()
    if ALLOWED_USERS and user not in ALLOWED_USERS:
        raise PermissionError("This account is not allowed to use this server.")
    return user


def normalize_date(value: str) -> str:
    """Convert a date string to YYYY-MM-DD, or raise ValueError."""
    text = str(value).strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError(
        f"Invalid date '{value}'. Use YYYY-MM-DD (for example 2026-10-08)."
    )


def validate_amount(amount: float) -> float:
    if amount is None or amount <= 0:
        raise ValueError("Amount must be greater than 0.")
    return round(float(amount), 2)


def _clean(name: str) -> str:
    return name.strip().lower().replace(" ", "_")


def load_categories() -> dict:
    with open(CATEGORIES_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def load_credit_sources() -> list:
    with open(CREDIT_SOURCES_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def validate_category(category: str, subcategory: str = ""):
    """Check an expense category and subcategory against categories.json."""
    categories = load_categories()
    cat = _clean(category)
    if cat not in categories:
        raise ValueError(
            f"Unknown category '{category}'. Valid categories: "
            f"{', '.join(categories)}"
        )
    sub = _clean(subcategory) if subcategory else ""
    if sub and sub not in categories[cat]:
        raise ValueError(
            f"Unknown subcategory '{subcategory}' for '{cat}'. Valid: "
            f"{', '.join(categories[cat])}"
        )
    return cat, sub


def validate_source(source: str) -> str:
    """Check a credit source against credit_sources.json."""
    sources = load_credit_sources()
    src = _clean(source)
    if src not in sources:
        raise ValueError(
            f"Unknown credit source '{source}'. Valid sources: {', '.join(sources)}"
        )
    return src


async def fetch_all(query: str, params: tuple = ()) -> list[dict]:
    """Run a SELECT and return rows as a list of dictionaries."""
    async with aiosqlite.connect(DB_PATH) as c:
        c.row_factory = aiosqlite.Row
        cur = await c.execute(query, params)
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


# ---------- Database setup (runs once at startup, so plain sqlite3 is fine) ----------

def init_db():
    with closing(sqlite3.connect(DB_PATH)) as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS expenses(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                date TEXT NOT NULL,
                amount REAL NOT NULL,
                category TEXT NOT NULL,
                subcategory TEXT DEFAULT '',
                note TEXT DEFAULT ''
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS credits(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                date TEXT NOT NULL,
                amount REAL NOT NULL,
                source TEXT NOT NULL,
                note TEXT DEFAULT ''
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_expenses_user_date ON expenses(user_id, date)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_credits_user_date ON credits(user_id, date)")
        c.commit()


init_db()


# ---------- Identity check tool ----------

@mcp.tool()
async def whoami() -> dict:
    '''Return the identity of the authenticated caller.'''
    return {"user": current_user()}


# ---------- Expense tools ----------

@mcp.tool()
async def add_expense(date: str,
                      amount: float,
                      category: str,
                      subcategory: str = "",
                      note: str = "") -> dict:
    '''Add a new expense. Date is YYYY-MM-DD. Category must exist in categories.json.'''
    user = current_user()
    date = normalize_date(date)
    amount = validate_amount(amount)
    category, subcategory = validate_category(category, subcategory)
    async with aiosqlite.connect(DB_PATH) as c:
        cur = await c.execute(
            "INSERT INTO expenses(user_id, date, amount, category, subcategory, note) "
            "VALUES (?,?,?,?,?,?)",
            (user, date, amount, category, subcategory, note),
        )
        await c.commit()
        return {"status": "ok", "id": cur.lastrowid}


@mcp.tool()
async def list_expenses(start_date: str, end_date: str) -> list[dict]:
    '''List expenses within an inclusive date range (YYYY-MM-DD).'''
    user = current_user()
    start_date = normalize_date(start_date)
    end_date = normalize_date(end_date)
    return await fetch_all(
        """
        SELECT id, date, amount, category, subcategory, note
        FROM expenses
        WHERE user_id = ? AND date BETWEEN ? AND ?
        ORDER BY date ASC, id ASC
        """,
        (user, start_date, end_date),
    )


@mcp.tool()
async def update_expense(id: int,
                         date: str | None = None,
                         amount: float | None = None,
                         category: str | None = None,
                         subcategory: str | None = None,
                         note: str | None = None) -> dict:
    '''Edit one expense by id. Only the fields you pass are changed.'''
    user = current_user()
    async with aiosqlite.connect(DB_PATH) as c:
        cur = await c.execute(
            "SELECT date, amount, category, subcategory, note "
            "FROM expenses WHERE id = ? AND user_id = ?",
            (id, user),
        )
        row = await cur.fetchone()
        if row is None:
            raise ValueError(f"No expense found with id {id}.")

        cur_date, cur_amount, cur_cat, cur_sub, cur_note = row

        new_date = normalize_date(date) if date is not None else cur_date
        new_amount = validate_amount(amount) if amount is not None else cur_amount
        new_note = note if note is not None else cur_note

        if category is not None or subcategory is not None:
            new_cat_input = category if category is not None else cur_cat
            # If the category changes and no subcategory is given, clear it.
            if subcategory is not None:
                new_sub_input = subcategory
            elif category is not None:
                new_sub_input = ""
            else:
                new_sub_input = cur_sub
            new_cat, new_sub = validate_category(new_cat_input, new_sub_input)
        else:
            new_cat, new_sub = cur_cat, cur_sub

        await c.execute(
            """
            UPDATE expenses
            SET date = ?, amount = ?, category = ?, subcategory = ?, note = ?
            WHERE id = ? AND user_id = ?
            """,
            (new_date, new_amount, new_cat, new_sub, new_note, id, user),
        )
        await c.commit()
        return {"status": "ok", "id": id}


@mcp.tool()
async def delete_expense(id: int) -> dict:
    '''Delete one expense by id.'''
    user = current_user()
    async with aiosqlite.connect(DB_PATH) as c:
        cur = await c.execute(
            "DELETE FROM expenses WHERE id = ? AND user_id = ?", (id, user)
        )
        await c.commit()
        if cur.rowcount == 0:
            raise ValueError(f"No expense found with id {id}.")
        return {"status": "ok", "deleted_id": id}


@mcp.tool()
async def summarize(start_date: str, end_date: str, category: str | None = None) -> list[dict]:
    '''Summarize expenses by category within an inclusive date range (YYYY-MM-DD).'''
    user = current_user()
    start_date = normalize_date(start_date)
    end_date = normalize_date(end_date)
    query = """
        SELECT category, SUM(amount) AS total_amount
        FROM expenses
        WHERE user_id = ? AND date BETWEEN ? AND ?
    """
    params = [user, start_date, end_date]

    if category:
        query += " AND category = ?"
        params.append(_clean(category))

    query += " GROUP BY category ORDER BY category ASC"
    return await fetch_all(query, tuple(params))


# ---------- Credit tools ----------

@mcp.tool()
async def add_credit(date: str,
                     amount: float,
                     source: str,
                     note: str = "") -> dict:
    '''Add a credit (money received). Date is YYYY-MM-DD. Source must exist in
    credit_sources.json (for example salary, refund, cashback).'''
    user = current_user()
    date = normalize_date(date)
    amount = validate_amount(amount)
    source = validate_source(source)
    async with aiosqlite.connect(DB_PATH) as c:
        cur = await c.execute(
            "INSERT INTO credits(user_id, date, amount, source, note) VALUES (?,?,?,?,?)",
            (user, date, amount, source, note),
        )
        await c.commit()
        return {"status": "ok", "id": cur.lastrowid}


@mcp.tool()
async def list_credits(start_date: str, end_date: str) -> list[dict]:
    '''List credits within an inclusive date range (YYYY-MM-DD).'''
    user = current_user()
    start_date = normalize_date(start_date)
    end_date = normalize_date(end_date)
    return await fetch_all(
        """
        SELECT id, date, amount, source, note
        FROM credits
        WHERE user_id = ? AND date BETWEEN ? AND ?
        ORDER BY date ASC, id ASC
        """,
        (user, start_date, end_date),
    )


@mcp.tool()
async def update_credit(id: int,
                        date: str | None = None,
                        amount: float | None = None,
                        source: str | None = None,
                        note: str | None = None) -> dict:
    '''Edit one credit by id. Only the fields you pass are changed.'''
    user = current_user()
    async with aiosqlite.connect(DB_PATH) as c:
        cur = await c.execute(
            "SELECT date, amount, source, note FROM credits WHERE id = ? AND user_id = ?",
            (id, user),
        )
        row = await cur.fetchone()
        if row is None:
            raise ValueError(f"No credit found with id {id}.")

        cur_date, cur_amount, cur_source, cur_note = row

        new_date = normalize_date(date) if date is not None else cur_date
        new_amount = validate_amount(amount) if amount is not None else cur_amount
        new_source = validate_source(source) if source is not None else cur_source
        new_note = note if note is not None else cur_note

        await c.execute(
            "UPDATE credits SET date = ?, amount = ?, source = ?, note = ? "
            "WHERE id = ? AND user_id = ?",
            (new_date, new_amount, new_source, new_note, id, user),
        )
        await c.commit()
        return {"status": "ok", "id": id}


@mcp.tool()
async def delete_credit(id: int) -> dict:
    '''Delete one credit by id.'''
    user = current_user()
    async with aiosqlite.connect(DB_PATH) as c:
        cur = await c.execute(
            "DELETE FROM credits WHERE id = ? AND user_id = ?", (id, user)
        )
        await c.commit()
        if cur.rowcount == 0:
            raise ValueError(f"No credit found with id {id}.")
        return {"status": "ok", "deleted_id": id}


# ---------- Reports ----------

@mcp.tool()
async def report(start_date: str, end_date: str, period: str = "month") -> dict:
    '''Income vs expense report grouped by period within an inclusive date range
    (YYYY-MM-DD). Period is "month", "quarter" or "year". Each row shows income
    (credits), expense and net (income minus expense).'''
    user = current_user()
    start_date = normalize_date(start_date)
    end_date = normalize_date(end_date)
    period = period.strip().lower()
    if period not in PERIOD_KEYS:
        raise ValueError(f"Invalid period '{period}'. Use month, quarter or year.")
    key = PERIOD_KEYS[period]  # taken from a fixed list, so safe to place in SQL

    query = f"""
        WITH e AS (
            SELECT {key} AS period, SUM(amount) AS total
            FROM expenses WHERE user_id = ? AND date BETWEEN ? AND ? GROUP BY period
        ),
        c AS (
            SELECT {key} AS period, SUM(amount) AS total
            FROM credits WHERE user_id = ? AND date BETWEEN ? AND ? GROUP BY period
        ),
        p AS (
            SELECT period FROM e UNION SELECT period FROM c
        )
        SELECT p.period AS period,
               COALESCE(c.total, 0) AS income,
               COALESCE(e.total, 0) AS expense,
               COALESCE(c.total, 0) - COALESCE(e.total, 0) AS net
        FROM p
        LEFT JOIN e ON e.period = p.period
        LEFT JOIN c ON c.period = p.period
        ORDER BY p.period ASC
    """
    rows = await fetch_all(
        query, (user, start_date, end_date, user, start_date, end_date)
    )

    for r in rows:
        for k in ("income", "expense", "net"):
            r[k] = round(r[k], 2)

    income = round(sum(r["income"] for r in rows), 2)
    expense = round(sum(r["expense"] for r in rows), 2)
    return {
        "period_type": period,
        "rows": rows,
        "total": {"income": income, "expense": expense, "net": round(income - expense, 2)},
    }


# ---------- Resources (shared reference data, same for every user) ----------

@mcp.resource("expense://categories", mime_type="application/json")
def categories():
    # Read fresh each time so you can edit the file without restarting
    with open(CATEGORIES_PATH, "r", encoding="utf-8") as f:
        return f.read()


@mcp.resource("expense://credit_sources", mime_type="application/json")
def credit_sources():
    with open(CREDIT_SOURCES_PATH, "r", encoding="utf-8") as f:
        return f.read()


if __name__ == "__main__":
    # 127.0.0.1 = reachable from this computer only. Tailscale Funnel forwards to it,
    # so the server is never opened to your local network.
    mcp.run(
        transport="http",
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8000")),
    )
