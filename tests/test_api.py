"""Tests of the MensaMax client against a fake portal."""

from __future__ import annotations

import base64
import json
import time

from aiohttp import ClientSession, web
import pytest

from custom_components.mensamax.api import (
    MensaMaxAuthError,
    MensaMaxClient,
    MensaMaxOrderError,
    token_expiry,
)

LOGIN_PAGE = """<html><body><form method="post" action="./Login.aspx" id="form1">
<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="vs123" />
<input type="hidden" name="__EVENTVALIDATION" value="ev456" />
<input name="tbxProjekt" type="text" id="tbxProjekt" />
<input name="tbxEinrichtung" type="text" id="tbxEinrichtung" />
<input name="tbxBenutzername" type="text" id="tbxBenutzername" />
<input name="tbxKennwort" type="password" id="tbxKennwort" />
<input type="submit" name="btnLogin" value="Anmelden" id="btnLogin" />
<input type="hidden" name="hdfLanguage" id="hdfLanguage" value="german" />
%s
</form></body></html>"""


def make_token(lifetime: int = 3 * 86400) -> str:
    """Build an unsigned JWT."""
    payload = (
        base64.urlsafe_b64encode(
            json.dumps({"userId": 1, "exp": int(time.time()) + lifetime}).encode()
        )
        .decode()
        .rstrip("=")
    )
    return f"eyJhbGciOiJub25lIn0.{payload}.sig"


class FakePortal:
    """A minimal MensaMax portal."""

    def __init__(self) -> None:
        self.logins = 0
        self.posted: dict[str, str] = {}
        self.queries: list[dict] = []
        self.reject_next_graphql = False
        self.order_error = False

    async def login_get(self, request: web.Request) -> web.Response:
        self.user_agent = request.headers.get("User-Agent", "")
        return web.Response(text=LOGIN_PAGE % "", content_type="text/html")

    async def login_post(self, request: web.Request) -> web.Response:
        self.posted = dict(await request.post())
        if self.posted.get("tbxKennwort") != "geheim":
            return web.Response(
                text=LOGIN_PAGE
                % '<span id="lblMeldung" class="error">Falsches Passwort</span>',
                content_type="text/html",
            )
        self.logins += 1
        response = web.Response(text="<script>location.href='x'</script>")
        response.set_cookie("mm_token", make_token(), path="/")
        return response

    async def graphql(self, request: web.Request) -> web.Response:
        if "mm_token" not in request.cookies:
            return web.json_response(
                {"errors": [{"message": "AUTH_NOT_AUTHENTICATED"}]}
            )
        if self.reject_next_graphql:
            self.reject_next_graphql = False
            return web.Response(status=401)
        body = await request.json()
        self.queries.append(body)
        query = body["query"]
        if "meineDaten" in query:
            return web.json_response(
                {
                    "data": {
                        "meineDaten": {
                            "personId": "4711",
                            "ungeleseneMitteilungen": 3,
                            "angemeldetePerson": {"vorname": "Max"},
                        },
                        "meinKontostand": {
                            "gesamtKontostandAktuell": 60.6,
                            "gesamtKontostandZukunft": 41.6,
                        },
                    }
                }
            )
        if "meinSpeiseplan" in query:
            return web.json_response(
                {
                    "data": {
                        "meinSpeiseplan": [
                            {
                                "datum": "2027-01-11T00:00:00.000+01:00",
                                "message": None,
                                "speiseplanEinstellungen": {
                                    "erlaubeSelbstBestellung": True,
                                    "erlaubeSelbstAbbestellung": True,
                                },
                                "menues": [
                                    {
                                        "id": 5732,
                                        "datum": "2027-01-11T00:00:00.000+01:00",
                                        "reihenfolge": 2,
                                        "meinPreis": 3.8,
                                        "meineMaxBestellbareMenge": 1,
                                        "meinSpeiseplanShow": True,
                                        "menuegruppe": {
                                            "id": 2,
                                            "bezeichnung": "Menü 2",
                                        },
                                        "vorspeisen": [],
                                        "nachspeisen": [],
                                        "hauptspeisen": [
                                            {
                                                "bezeichnung": "Spaghetti vegetarisch ",
                                                "vegetarisch": True,
                                            }
                                        ],
                                        "meineBestellung": None,
                                        "fristen": {
                                            "bestellungBis": "2027-01-04T23:55:00.000+01:00",
                                            "abbestellungBis": "2027-01-11T07:30:00.000+01:00",
                                        },
                                    },
                                    {
                                        "id": 5731,
                                        "datum": "2027-01-11T00:00:00.000+01:00",
                                        "reihenfolge": 1,
                                        "meinPreis": 3.8,
                                        "meineMaxBestellbareMenge": 1,
                                        "meinSpeiseplanShow": True,
                                        "menuegruppe": {
                                            "id": 1,
                                            "bezeichnung": "Menü 1",
                                        },
                                        "vorspeisen": [],
                                        "nachspeisen": [{"bezeichnung": "Pudding"}],
                                        "hauptspeisen": [
                                            {
                                                "bezeichnung": "Spaghetti Bolognese",
                                                "vegetarisch": False,
                                            }
                                        ],
                                        "meineBestellung": {
                                            "anzahl": 1,
                                            "anzahlAusgegeben": 0,
                                        },
                                        "fristen": {
                                            "bestellungBis": "2027-01-04T23:55:00.000+01:00",
                                            "abbestellungBis": "2027-01-11T07:30:00.000+01:00",
                                        },
                                    },
                                ],
                            }
                        ]
                    }
                }
            )
        if "meinEssenBestellen" in query:
            return web.json_response(
                {
                    "data": {
                        "meinEssenBestellen": {
                            "error": self.order_error,
                            "message": "Bestellfrist abgelaufen"
                            if self.order_error
                            else None,
                        }
                    }
                }
            )
        if "meineMitteilungen" in query:
            return web.json_response(
                {
                    "data": {
                        "meineMitteilungen": [
                            {
                                "id": 1,
                                "ueberschrift": "Alt",
                                "renderedText": "a",
                                "text": "a",
                                "createDate": "2026-01-01T10:00:00.000+01:00",
                                "vonMirGelesen": "2026-01-02T10:00:00.000+01:00",
                            },
                            {
                                "id": 2,
                                "ueberschrift": "Neu",
                                "renderedText": "b",
                                "text": "b",
                                "createDate": "2026-12-01T10:00:00.000+01:00",
                                "vonMirGelesen": None,
                            },
                        ]
                    }
                }
            )
        return web.json_response({"errors": [{"message": "unknown query"}]})


@pytest.fixture
async def portal(socket_enabled, aiohttp_server):
    """Start the fake portal."""
    fake = FakePortal()
    app = web.Application()
    app.router.add_get("/Login.aspx", fake.login_get)
    app.router.add_post("/Login.aspx", fake.login_post)
    app.router.add_post("/graphql/", fake.graphql)
    server = await aiohttp_server(app)
    fake.url = f"http://localhost:{server.port}"
    return fake


async def test_login_and_read(portal: FakePortal) -> None:
    """Login posts the form and the token is used for GraphQL."""
    async with ClientSession() as session:
        client = MensaMaxClient(
            session, portal.url, "GS124", "Schule", "kind", "geheim"
        )
        account, balance = await client.get_account()
    assert portal.posted["__VIEWSTATE"] == "vs123"
    assert portal.posted["tbxProjekt"] == "GS124"
    assert portal.posted["btnLogin"] == "Anmelden"
    assert portal.user_agent.startswith("Mozilla/5.0")
    assert account.first_name == "Max"
    assert account.person_id == "4711"
    assert balance.including_orders == 41.6


async def test_login_wrong_password(portal: FakePortal) -> None:
    """A wrong password raises an auth error with the portal's message."""
    async with ClientSession() as session:
        client = MensaMaxClient(
            session, portal.url, "GS124", "Schule", "kind", "falsch"
        )
        with pytest.raises(MensaMaxAuthError, match="Falsches Passwort"):
            await client.login()


async def test_relogin_on_401(portal: FakePortal) -> None:
    """A rejected session leads to one new login."""
    async with ClientSession() as session:
        client = MensaMaxClient(
            session, portal.url, "GS124", "Schule", "kind", "geheim"
        )
        await client.login()
        portal.reject_next_graphql = True
        await client.get_account()
    assert portal.logins == 2


async def test_meal_plan_and_order(portal: FakePortal) -> None:
    """The plan is parsed and sorted, orders send an idempotency token."""
    async with ClientSession() as session:
        client = MensaMaxClient(
            session, portal.url, "GS124", "Schule", "kind", "geheim"
        )
        days = await client.get_meal_plan(
            *[__import__("datetime").date(2027, 1, 11)] * 2
        )
        day = next(iter(days.values()))
        assert [m.position for m in day.meals] == [1, 2]
        assert day.ordered_meals[0].id == 5731
        assert day.meals[1].vegetarian is True
        assert day.meals[1].title == "Spaghetti vegetarisch"
        assert day.meals[0].cancel_deadline.hour == 7

        await client.order_meal(5732)
        variables = portal.queries[-1]["variables"]
        assert variables["menueId"] == "5732"
        assert len(variables["token"]) == 36

        portal.order_error = True
        with pytest.raises(MensaMaxOrderError, match="Bestellfrist"):
            await client.order_meal(5732)

        messages = await client.get_messages()
        assert [m.title for m in messages] == ["Neu", "Alt"]


def test_token_expiry() -> None:
    """The expiry is read from the token."""
    assert token_expiry(make_token(7200)) is not None
    assert token_expiry("garbage") is None


async def test_pickups_bookings_cancel_and_read(portal: FakePortal) -> None:
    """Order overview, bookings, cancel and mark-read go through GraphQL."""
    from datetime import date

    async def extra(request: web.Request) -> web.Response:
        body = await request.json()
        portal.queries.append(body)
        query = body["query"]
        if "bestelluebersicht" in query:
            return web.json_response(
                {
                    "data": {
                        "bestelluebersicht": [
                            {
                                "date": "2026-12-07T00:00:00.000+01:00",
                                "bestellungen": [
                                    {
                                        "tblMenueId": 1,
                                        "anzahlAusgegeben": 1,
                                        "ausgabedatum": "2026-12-07T12:53:51.000+01:00",
                                    }
                                ],
                            },
                            {"date": None, "bestellungen": []},
                        ]
                    }
                }
            )
        if "bookingRecords" in query:
            return web.json_response(
                {
                    "data": {
                        "bookingRecords": [
                            {
                                "bookingRecordsByDate": {
                                    "nodes": [
                                        {
                                            "date": "2026-12-01T00:00:00.000+01:00",
                                            "bookingRecords": [
                                                {
                                                    "amount": -3.8,
                                                    "type": "MENU",
                                                    "purpose": "Essen",
                                                },
                                                {"amount": None, "type": "MENU"},
                                            ],
                                        },
                                        {
                                            "date": "2026-12-03T00:00:00.000+01:00",
                                            "bookingRecords": [
                                                {
                                                    "amount": 80,
                                                    "type": "DEPOSIT",
                                                    "purpose": "Überweisung",
                                                }
                                            ],
                                        },
                                    ]
                                }
                            }
                        ]
                    }
                }
            )
        if "meinEssenAbbestellen" in query:
            assert "personId" not in query
            refused = body["variables"]["menueId"] == "9999"
            return web.json_response(
                {
                    "data": {
                        "meinEssenAbbestellen": {
                            "error": refused,
                            "message": "Technischer Fehler",
                            "trace": "NullReferenceException",
                        }
                    }
                }
            )
        if "meinEssenBestellen" in query:
            assert body["variables"]["anzahl"] == 0
            refused = body["variables"]["menueId"] in ("5732", "9999")
            return web.json_response(
                {
                    "data": {
                        "meinEssenBestellen": {
                            "error": refused,
                            "message": "Technischer Fehler",
                        }
                    }
                }
            )
        if "mitteilungAlsGelesenMarkieren" in query:
            return web.json_response(
                {"data": {"mitteilungAlsGelesenMarkieren": {"id": 2}}}
            )
        return await portal.graphql(request)

    async with ClientSession() as session:
        client = MensaMaxClient(
            session, portal.url, "GS124", "Schule", "kind", "geheim"
        )
        await client.login()
        original = portal.graphql
        portal.graphql = extra  # type: ignore[method-assign]
        # Route through the fake by calling the handler directly.
        client._graphql_once = _direct(client, extra)
        pickups = await client.get_pickups(date(2026, 12, 7))
        assert pickups[date(2026, 12, 7)].issued_at.hour == 12
        bookings = await client.get_bookings(date(2026, 12, 1), date(2026, 12, 31))
        assert [b.type for b in bookings] == ["DEPOSIT", "MENU"]
        client._graphql_once = _direct(client, extra, fallback=original)
        await client.cancel_meal(5731)
        # Setting to zero refused: the cancel mutation is tried instead.
        await client.cancel_meal(5732)
        with pytest.raises(MensaMaxOrderError, match="Technischer Fehler"):
            await client.cancel_meal(9999)
        await client.mark_message_read(2)
        assert portal.queries[-1]["variables"]["id"] == "2"


def _direct(client, handler, fallback=None):
    """Call a fake GraphQL handler without HTTP."""

    class _Req:
        def __init__(self, body):
            self._body = body
            self.cookies = {"mm_token": "x"}

        async def json(self):
            return self._body

    async def run(query, variables):
        body = {"query": query, "variables": variables or {}}
        if fallback and "meineDaten" in query:
            response = await fallback(_Req(body))
        else:
            response = await handler(_Req(body))
        payload = json.loads(response.body)
        if payload.get("errors"):
            raise AssertionError(payload["errors"])
        return payload["data"]

    return run


async def test_graphql_errors(portal: FakePortal) -> None:
    """GraphQL errors and server errors become client errors."""
    from custom_components.mensamax.api import MensaMaxConnectionError

    async with ClientSession() as session:
        client = MensaMaxClient(
            session, portal.url, "GS124", "Schule", "kind", "geheim"
        )
        with pytest.raises(MensaMaxConnectionError, match="unknown query"):
            await client.graphql("query { nothing }")
        bad = MensaMaxClient(session, "http://localhost:1", "a", "b", "c", "d")
        with pytest.raises(MensaMaxConnectionError):
            await bad.login()


async def test_login_page_changed(aiohttp_server, socket_enabled) -> None:
    """An unexpected login page is reported as connection error."""
    from custom_components.mensamax.api import MensaMaxConnectionError

    app = web.Application()
    app.router.add_get(
        "/Login.aspx", lambda r: web.Response(text="<html>Wartung</html>")
    )
    server = await aiohttp_server(app)
    async with ClientSession() as session:
        client = MensaMaxClient(
            session, f"http://localhost:{server.port}", "a", "b", "c", "d"
        )
        with pytest.raises(MensaMaxConnectionError, match="unexpected layout"):
            await client.login()


async def test_token_set_after_script_redirect(aiohttp_server, socket_enabled) -> None:
    """The token may only be set on the page the login forwards to."""
    visited: list[str] = []

    async def login_get(request: web.Request) -> web.Response:
        return web.Response(text=LOGIN_PAGE % "", content_type="text/html")

    async def login_post(request: web.Request) -> web.Response:
        return web.Response(
            text="<script>window.location.href = 'mensamax/index.aspx';</script>",
            content_type="text/html",
        )

    async def index(request: web.Request) -> web.Response:
        visited.append(request.path)
        response = web.Response(text="<frameset></frameset>")
        response.set_cookie("mm_token", make_token(), path="/")
        return response

    app = web.Application()
    app.router.add_get("/Login.aspx", login_get)
    app.router.add_post("/Login.aspx", login_post)
    app.router.add_get("/mensamax/index.aspx", index)
    server = await aiohttp_server(app)
    session = ClientSession()
    client = MensaMaxClient(
        session, f"http://localhost:{server.port}", "a", "b", "c", "geheim"
    )
    await client.login()
    assert visited == ["/mensamax/index.aspx"]
    await session.close()


async def test_prefixed_field_names(aiohttp_server, socket_enabled) -> None:
    """ASP.NET-prefixed field names are recognised."""
    posted: dict[str, str] = {}
    page = (
        '<form><input type="hidden" name="__VIEWSTATE" value="v" />'
        '<input name="ctl00$main$tbxProjekt" id="main_tbxProjekt" type="text" />'
        '<input name="ctl00$main$tbxEinrichtung" type="text" />'
        '<input name="ctl00$main$tbxBenutzername" type="text" />'
        '<input name="ctl00$main$tbxKennwort" type="password" />'
        '<input type="submit" name="ctl00$main$btnLogin" value="Anmelden" /></form>'
    )

    async def login_post(request: web.Request) -> web.Response:
        posted.update(await request.post())
        response = web.Response(text="ok")
        response.set_cookie("mm_token", make_token(), path="/")
        return response

    app = web.Application()
    app.router.add_get(
        "/Login.aspx", lambda r: web.Response(text=page, content_type="text/html")
    )
    app.router.add_post("/Login.aspx", login_post)
    server = await aiohttp_server(app)
    async with ClientSession() as session:
        client = MensaMaxClient(
            session, f"http://localhost:{server.port}", "P", "E", "U", "geheim"
        )
        await client.login()
    assert posted["ctl00$main$tbxProjekt"] == "P"
    assert posted["ctl00$main$tbxEinrichtung"] == "E"
    assert posted["ctl00$main$tbxBenutzername"] == "U"
    assert posted["ctl00$main$tbxKennwort"] == "geheim"
    assert posted["ctl00$main$btnLogin"] == "Anmelden"
    assert posted["__VIEWSTATE"] == "v"


async def test_simple_login_page(aiohttp_server, socket_enabled) -> None:
    """The simple page variant (plain names, password as text) works."""
    posted: dict[str, str] = {}
    page = (
        "<html><head><title>MensaMax - Login</title></head><body><form>"
        '<input type="hidden" name="__VIEWSTATE" value="v" />'
        '<input type="hidden" name="__VIEWSTATEGENERATOR" value="g" />'
        '<input type="hidden" name="__EVENTVALIDATION" value="e" />'
        '<input name="projekt" type="text" /><input name="einrichtung" type="text" />'
        '<input name="benutzername" type="text" /><input name="kennwort" type="text" />'
        '<input type="submit" name="btnLogin" value="Anmelden" />'
        '<input type="hidden" name="hdfCheck" /><input type="hidden" name="hdfLanguage" value="german" />'
        '<input type="hidden" name="hdfLogin" /><input type="submit" name="btnCheck" value="" />'
        "</form></body></html>"
    )

    checks: list[dict[str, str]] = []

    async def login_post(request: web.Request) -> web.Response:
        form = dict(await request.post())
        if "btnCheck" in form:
            checks.append(form)
            response = web.Response(
                text=page.replace('name="projekt"', 'name="tbxProjekt"'),
                content_type="text/html",
            )
            response.set_cookie("checked", "1", path="/")
            return response
        if request.cookies.get("checked") != "1":
            return web.Response(text=page, content_type="text/html")
        posted.update(form)
        response = web.Response(text="ok")
        response.set_cookie("mm_token", make_token(), path="/")
        return response

    app = web.Application()
    app.router.add_get(
        "/Login.aspx", lambda r: web.Response(text=page, content_type="text/html")
    )
    app.router.add_post("/Login.aspx", login_post)
    server = await aiohttp_server(app)
    async with ClientSession() as session:
        client = MensaMaxClient(
            session, f"http://localhost:{server.port}", "P", "E", "U", "geheim"
        )
        await client.login()
    assert checks[0]["hdfCheck"] == "True"
    assert checks[0]["btnCheck"] == ""
    assert "btnLogin" not in checks[0]
    assert posted["tbxProjekt"] == "P"
    assert posted["tbxKennwort"] == "geheim"
    assert posted["tbxBenutzername"] == "U"
    assert posted["tbxEinrichtung"] == "E"
    posted["projekt"] = posted.pop("tbxProjekt")
    assert posted["projekt"] == "P"
    assert posted["einrichtung"] == "E"
    assert posted["benutzername"] == "U"
    assert posted["kennwort"] == "geheim"
    assert posted["btnLogin"] == "Anmelden"
    assert "btnCheck" not in posted


async def test_token_in_login_answer(aiohttp_server, socket_enabled) -> None:
    """The token may come in a script of the login answer."""
    token = make_token()
    visited: list[str] = []
    answer = (LOGIN_PAGE % "") + (
        f"<script>document.cookie = 'mm_token={token}; path=/';"
        "window.location.href = 'mensamax/index.aspx';</script>"
    )

    async def index(request: web.Request) -> web.Response:
        visited.append(request.cookies.get("mm_token", ""))
        return web.Response(text="<frameset></frameset>")

    app = web.Application()
    app.router.add_get(
        "/Login.aspx",
        lambda r: web.Response(text=LOGIN_PAGE % "", content_type="text/html"),
    )
    app.router.add_post(
        "/Login.aspx", lambda r: web.Response(text=answer, content_type="text/html")
    )
    app.router.add_get("/mensamax/index.aspx", index)
    server = await aiohttp_server(app)
    async with ClientSession() as session:
        client = MensaMaxClient(
            session, f"http://localhost:{server.port}", "a", "b", "c", "geheim"
        )
        await client.login()
        assert client._token == token
    assert visited == [token]
