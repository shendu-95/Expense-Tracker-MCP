import asyncio

from fastmcp import Client

URL = "http://127.0.0.1:8000/mcp"


def data(result):
    """Return the tool result as plain Python data."""
    return result.data if result.data is not None else result.structured_content


async def as_user(token, label, steps):
    async with Client(URL, auth=token) as client:
        print(f"== {label}")
        await steps(client)


async def alice(client):
    print("whoami:", data(await client.call_tool("whoami", {})))
    r = await client.call_tool("add_expense", {
        "date": "2026-10-08", "amount": 12.5, "category": "food",
        "subcategory": "groceries", "note": "alice milk"})
    print("add:", data(r))
    r = await client.call_tool("add_credit", {
        "date": "2026-10-01", "amount": 1000, "source": "salary"})
    print("credit:", data(r))


async def bob(client):
    print("whoami:", data(await client.call_tool("whoami", {})))
    r = await client.call_tool("add_expense", {
        "date": "2026-10-09", "amount": 99, "category": "transport",
        "subcategory": "fuel", "note": "bob fuel"})
    print("add:", data(r))


async def list_own(client):
    rows = data(await client.call_tool("list_expenses", {
        "start_date": "2026-01-01", "end_date": "2026-12-31"}))
    print("list_expenses:", rows)
    print("report:", data(await client.call_tool("report", {
        "start_date": "2026-01-01", "end_date": "2026-12-31"})))


async def bob_tries_alice_row(client):
    # Alice's expense id is 1. Bob must not be able to read, change or delete it.
    for name, args in [
        ("update_expense", {"id": 1, "note": "hacked by bob"}),
        ("delete_expense", {"id": 1}),
    ]:
        try:
            r = await client.call_tool(name, args)
            print(f"{name} on alice's row: ALLOWED (BAD) ->", data(r))
        except Exception as e:
            print(f"{name} on alice's row: blocked ->", str(e)[:80])


async def main():
    await as_user("dev-alice-token", "alice adds", alice)
    await as_user("dev-bob-token", "bob adds", bob)
    await as_user("dev-alice-token", "alice lists", list_own)
    await as_user("dev-bob-token", "bob lists", list_own)
    await as_user("dev-bob-token", "bob attacks alice's row", bob_tries_alice_row)
    await as_user("dev-alice-token", "alice lists again (must be unchanged)", list_own)

    print("== no token")
    try:
        async with Client(URL) as client:
            await client.call_tool("whoami", {})
        print("no token: ALLOWED (BAD)")
    except Exception as e:
        print("no token: blocked ->", type(e).__name__, str(e)[:80])

    print("== wrong token")
    try:
        async with Client(URL, auth="not-a-real-token") as client:
            await client.call_tool("whoami", {})
        print("wrong token: ALLOWED (BAD)")
    except Exception as e:
        print("wrong token: blocked ->", type(e).__name__, str(e)[:80])


asyncio.run(main())
