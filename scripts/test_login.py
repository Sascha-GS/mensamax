"""Check the MensaMax login and the read-only queries from your own computer.

Usage (Python 3.12+ with aiohttp installed):
    pip install aiohttp
    python scripts/test_login.py

Nothing is ordered, cancelled or changed. The password is asked for and not
stored.
"""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
import getpass
import importlib.util
from pathlib import Path
import sys

import aiohttp

API = (
    Path(__file__).resolve().parent.parent / "custom_components" / "mensamax" / "api.py"
)
spec = importlib.util.spec_from_file_location("mensamax_api", API)
api = importlib.util.module_from_spec(spec)
sys.modules["mensamax_api"] = api
spec.loader.exec_module(api)


def ask() -> tuple[str, str, str, str, str]:
    """Ask for the credentials."""
    host = input("Server [mensahome.de]: ").strip() or "mensahome.de"
    project = input("Projekt: ").strip()
    facility = input("Einrichtung: ").strip()
    username = input("Benutzername: ").strip()
    password = getpass.getpass("Passwort: ")
    return host, project, facility, username, password


async def main(
    host: str, project: str, facility: str, username: str, password: str
) -> None:
    """Log in and run the read-only queries."""
    async with aiohttp.ClientSession() as session:
        client = api.MensaMaxClient(
            session, host, project, facility, username, password
        )
        print("\n1. Login …", end=" ")
        await client.login()
        print("ok, Token gültig bis", client._token_expiry)

        account, balance = await client.get_account()
        print(
            f"2. Konto: {account.first_name}, ungelesene Mitteilungen: {account.unread_messages}"
        )
        print(
            f"   Kontostand {balance.current} €, inkl. Bestellungen {balance.including_orders} €"
        )

        today = date.today()
        days = await client.get_meal_plan(today, today + timedelta(days=14))
        print(f"3. Speiseplan: {len(days)} Tage")
        for day in sorted(days)[:5]:
            for meal in days[day].meals:
                mark = "✔" if meal.ordered else " "
                print(f"   {mark} {day:%a %d.%m.} {meal.menu_name}: {meal.title[:60]}")

        pickups = await client.get_pickups(today)
        print(f"4. Ausgaben diese Woche: {len(pickups)}")
        messages = await client.get_messages()
        print(
            f"5. Mitteilungen: {len(messages)}, neueste: {messages[0].title if messages else '-'}"
        )
        bookings = await client.get_bookings(today.replace(day=1), today)
        print(f"6. Buchungen diesen Monat: {len(bookings)}")
        print("\nAlles in Ordnung.")


if __name__ == "__main__":
    asyncio.run(main(*ask()))
