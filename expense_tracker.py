import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime

from fastmcp import FastMCP

BASE_DIR = os.path.dirname(__file__)
DB_PATH = os.path.join(BASE_DIR, "expenses.db")
CATEGORIES_PATH = os.path.join(BASE_DIR, "categories.json")
CREDIT_SOURCES_PATH = os.path.join(BASE_DIR, "credit_sources.json")

DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m-%d-%Y")
ISO_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# SQL expressions that turn a YYYY-MM-DD date into a period label.
PERIOD_KEYS = {
    "month": "substr(date, 1, 7)",
    "quarter": "substr(date, 1, 4) || '-Q' || ((CAST(substr(date, 6, 2) AS INTEGER) + 2) / 3)",
    "year": "substr(date, 1, 4)",
}

mcp = FastMCP("ExpenseTracker")


# ---------- Helpers ----------

def db():
    """Open a connection that is closed automatically after use."""
    return closing(sqlite3.connect(DB_PATH))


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


# ---------- Database setup ----------

def init_db():
    with db() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS expenses(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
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
                date TEXT NOT NULL,
                amount REAL NOT NULL,
                source TEXT NOT NULL,
                note TEXT DEFAULT ''
            )
        """)

        # One-time cleanup: convert old non-ISO dates (for example 10/08/2026).
        for table in ("expenses", "credits"):
            rows = c.execute(f"SELECT id, date FROM {table}").fetchall()
            for row_id, value in rows:
                if ISO_PATTERN.match(value):
                    continue
                try:
                    fixed = normalize_date(value)
                except ValueError:
                    continue
                c.execute(f"UPDATE {table} SET date = ? WHERE id = ?", (fixed, row_id))
        c.commit()


init_db()


# ---------- Expense tools ----------

@mcp.tool()
def add_expense(date: str,
                amount: float,
                category: str,
                subcategory: str = "",
                note: str = "") -> dict:
    '''Add a new expense. Date is YYYY-MM-DD. Category must exist in categories.json.'''
    date = normalize_date(date)
    amount = validate_amount(amount)
    category, subcategory = validate_category(category, subcategory)
    with db() as c:
        cur = c.execute(
            "INSERT INTO expenses(date, amount, category, subcategory, note) VALUES (?,?,?,?,?)",
            (date, amount, category, subcategory, note)
        )
        c.commit()
        return {"status": "ok", "id": cur.lastrowid}


@mcp.tool()
def list_expenses(start_date: str, end_date: str):
    '''List expenses within an inclusive date range (YYYY-MM-DD).'''
    start_date = normalize_date(start_date)
    end_date = normalize_date(end_date)
    with db() as c:
        cur = c.execute(
            """
            SELECT id, date, amount, category, subcategory, note
            FROM expenses
            WHERE date BETWEEN ? AND ?
            ORDER BY date ASC, id ASC
            """,
            (start_date, end_date)
        )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


@mcp.tool()
def update_expense(id: int,
                   date: str | None = None,
                   amount: float | None = None,
                   category: str | None = None,
                   subcategory: str | None = None,
                   note: str | None = None) -> dict:
    '''Edit one expense by id. Only the fields you pass are changed.'''
    with db() as c:
        row = c.execute(
            "SELECT date, amount, category, subcategory, note FROM expenses WHERE id = ?",
            (id,)
        ).fetchone()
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

        c.execute(
            """
            UPDATE expenses
            SET date = ?, amount = ?, category = ?, subcategory = ?, note = ?
            WHERE id = ?
            """,
            (new_date, new_amount, new_cat, new_sub, new_note, id)
        )
        c.commit()
        return {"status": "ok", "id": id}


@mcp.tool()
def delete_expense(id: int) -> dict:
    '''Delete one expense by id.'''
    with db() as c:
        cur = c.execute("DELETE FROM expenses WHERE id = ?", (id,))
        c.commit()
        if cur.rowcount == 0:
            raise ValueError(f"No expense found with id {id}.")
        return {"status": "ok", "deleted_id": id}


@mcp.tool()
def summarize(start_date: str, end_date: str, category: str | None = None):
    '''Summarize expenses by category within an inclusive date range (YYYY-MM-DD).'''
    start_date = normalize_date(start_date)
    end_date = normalize_date(end_date)
    with db() as c:
        query = """
            SELECT category, SUM(amount) AS total_amount
            FROM expenses
            WHERE date BETWEEN ? AND ?
        """
        params = [start_date, end_date]

        if category:
            query += " AND category = ?"
            params.append(_clean(category))

        query += " GROUP BY category ORDER BY category ASC"

        cur = c.execute(query, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


# ---------- Credit tools ----------

@mcp.tool()
def add_credit(date: str,
               amount: float,
               source: str,
               note: str = "") -> dict:
    '''Add a credit (money received). Date is YYYY-MM-DD. Source must exist in
    credit_sources.json (for example salary, refund, cashback).'''
    date = normalize_date(date)
    amount = validate_amount(amount)
    source = validate_source(source)
    with db() as c:
        cur = c.execute(
            "INSERT INTO credits(date, amount, source, note) VALUES (?,?,?,?)",
            (date, amount, source, note)
        )
        c.commit()
        return {"status": "ok", "id": cur.lastrowid}


@mcp.tool()
def list_credits(start_date: str, end_date: str):
    '''List credits within an inclusive date range (YYYY-MM-DD).'''
    start_date = normalize_date(start_date)
    end_date = normalize_date(end_date)
    with db() as c:
        cur = c.execute(
            """
            SELECT id, date, amount, source, note
            FROM credits
            WHERE date BETWEEN ? AND ?
            ORDER BY date ASC, id ASC
            """,
            (start_date, end_date)
        )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


@mcp.tool()
def update_credit(id: int,
                  date: str | None = None,
                  amount: float | None = None,
                  source: str | None = None,
                  note: str | None = None) -> dict:
    '''Edit one credit by id. Only the fields you pass are changed.'''
    with db() as c:
        row = c.execute(
            "SELECT date, amount, source, note FROM credits WHERE id = ?", (id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"No credit found with id {id}.")

        cur_date, cur_amount, cur_source, cur_note = row

        new_date = normalize_date(date) if date is not None else cur_date
        new_amount = validate_amount(amount) if amount is not None else cur_amount
        new_source = validate_source(source) if source is not None else cur_source
        new_note = note if note is not None else cur_note

        c.execute(
            "UPDATE credits SET date = ?, amount = ?, source = ?, note = ? WHERE id = ?",
            (new_date, new_amount, new_source, new_note, id)
        )
        c.commit()
        return {"status": "ok", "id": id}


@mcp.tool()
def delete_credit(id: int) -> dict:
    '''Delete one credit by id.'''
    with db() as c:
        cur = c.execute("DELETE FROM credits WHERE id = ?", (id,))
        c.commit()
        if cur.rowcount == 0:
            raise ValueError(f"No credit found with id {id}.")
        return {"status": "ok", "deleted_id": id}


# ---------- Reports ----------

@mcp.tool()
def report(start_date: str, end_date: str, period: str = "month") -> dict:
    '''Income vs expense report grouped by period within an inclusive date range
    (YYYY-MM-DD). Period is "month", "quarter" or "year". Each row shows income
    (credits), expense and net (income minus expense).'''
    start_date = normalize_date(start_date)
    end_date = normalize_date(end_date)
    period = period.strip().lower()
    if period not in PERIOD_KEYS:
        raise ValueError(f"Invalid period '{period}'. Use month, quarter or year.")
    key = PERIOD_KEYS[period]  # taken from a fixed list, so safe to place in SQL

    query = f"""
        WITH e AS (
            SELECT {key} AS period, SUM(amount) AS total
            FROM expenses WHERE date BETWEEN ? AND ? GROUP BY period
        ),
        c AS (
            SELECT {key} AS period, SUM(amount) AS total
            FROM credits WHERE date BETWEEN ? AND ? GROUP BY period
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
    with db() as c:
        cur = c.execute(query, (start_date, end_date, start_date, end_date))
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]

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


# ---------- Resources ----------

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
    mcp.run()
