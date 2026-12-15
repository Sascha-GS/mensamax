"""Asynchronous client for the MensaMax web portal.

MensaMax has no public API. The client logs in through the portal's login
form (``Login.aspx``), which sets the ``mm_token`` cookie, and then talks to
the GraphQL endpoint that the portal and the MensaMax app use themselves.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
import json
import logging
import re
from typing import Any
import uuid

import aiohttp
from yarl import URL

_LOGGER = logging.getLogger(__name__)

DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=30)
# The portal serves a reduced login page to unknown clients that does not
# issue the token, so the client identifies like the browser it imitates.
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        " (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}
TOKEN_COOKIE = "mm_token"
# Log in again this long before the token expires.
TOKEN_REFRESH_MARGIN = timedelta(hours=1)


class MensaMaxError(Exception):
    """Base error of the MensaMax client."""


class MensaMaxConnectionError(MensaMaxError):
    """The portal could not be reached or answered unexpectedly."""


class MensaMaxAuthError(MensaMaxError):
    """Login failed or the session is no longer valid."""


class MensaMaxOrderError(MensaMaxError):
    """The portal refused an order or a cancellation."""


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------


@dataclass(slots=True)
class Meal:
    """One menu offered on one day."""

    id: int
    day: date
    menu_name: str
    position: int
    starters: list[str]
    main_courses: list[str]
    desserts: list[str]
    vegetarian: bool
    price: float | None
    max_quantity: int
    ordered_quantity: int
    issued_quantity: int
    order_deadline: datetime | None
    cancel_deadline: datetime | None
    dish_id: int | None = None

    @property
    def ordered(self) -> bool:
        """Return True if this meal is ordered."""
        return self.ordered_quantity > 0

    @property
    def picked_up(self) -> bool:
        """Return True if this meal has been handed out."""
        return self.issued_quantity > 0

    @property
    def title(self) -> str:
        """Return a short description: the main course(s)."""
        return ", ".join(self.main_courses) or ", ".join(self.starters + self.desserts)

    @property
    def description(self) -> str:
        """Return all courses as one text."""
        parts = [*self.starters, *self.main_courses, *self.desserts]
        return "\n".join(parts)

    def as_dict(self) -> dict[str, Any]:
        """Return the meal as a JSON-serialisable dict."""
        return {
            "id": self.id,
            "date": self.day.isoformat(),
            "menu": self.menu_name,
            "menu_number": self.position,
            "starters": self.starters,
            "main_courses": self.main_courses,
            "desserts": self.desserts,
            "vegetarian": self.vegetarian,
            "price": self.price,
            "ordered": self.ordered,
            "picked_up": self.picked_up,
            "order_deadline": _iso(self.order_deadline),
            "cancel_deadline": _iso(self.cancel_deadline),
            "dish_id": self.dish_id,
        }


@dataclass(slots=True)
class MealDay:
    """The menu plan of one day."""

    day: date
    meals: list[Meal]
    message: str | None
    self_order_allowed: bool
    self_cancel_allowed: bool

    @property
    def ordered_meals(self) -> list[Meal]:
        """Return the ordered meals of this day."""
        return [meal for meal in self.meals if meal.ordered]


@dataclass(slots=True)
class Message:
    """A message (Mitteilung) in the portal."""

    id: int
    title: str
    text: str
    created: datetime | None
    read: datetime | None


@dataclass(slots=True)
class Booking:
    """One booking on the account."""

    day: date
    amount: float
    type: str
    purpose: str


@dataclass(slots=True)
class Account:
    """The signed-in person."""

    person_id: str
    first_name: str
    unread_messages: int


@dataclass(slots=True)
class Balance:
    """Account balance."""

    current: float | None
    including_orders: float | None


@dataclass(slots=True)
class Pickup:
    """When an ordered meal was handed out."""

    menu_id: int
    day: date
    issued_at: datetime | None


@dataclass(slots=True)
class MensaMaxData:
    """Everything the integration polls."""

    account: Account
    balance: Balance
    days: dict[date, MealDay] = field(default_factory=dict)
    pickups: dict[date, Pickup] = field(default_factory=dict)
    messages: list[Message] = field(default_factory=list)
    bookings: list[Booking] = field(default_factory=list)


# --------------------------------------------------------------------------
# GraphQL documents
# --------------------------------------------------------------------------

_MENU_FIELDS = """
  id datum reihenfolge meinPreis meineMaxBestellbareMenge meinSpeiseplanShow
  menuegruppe { id bezeichnung }
  vorspeisen { bezeichnung }
  hauptspeisen { id bezeichnung vegetarisch }
  nachspeisen { bezeichnung }
  meineBestellung { anzahl anzahlAusgegeben }
  fristen { bestellungBis abbestellungBis }
"""

QUERY_ACCOUNT = """
query MensaMaxAccount {
  meineDaten { personId ungeleseneMitteilungen angemeldetePerson { vorname } }
  meinKontostand { gesamtKontostandAktuell gesamtKontostandZukunft }
}
"""

QUERY_MEAL_PLAN = (
    """
query MensaMaxMealPlan($von: DateTime!, $bis: DateTime!) {
  meinSpeiseplan(von: $von, bis: $bis) {
    datum message
    speiseplanEinstellungen { erlaubeSelbstBestellung erlaubeSelbstAbbestellung }
    menues { """
    + _MENU_FIELDS
    + """ }
  }
}
"""
)

QUERY_ORDER_OVERVIEW = """
query MensaMaxOrderOverview($kw: Int!, $year: Int!) {
  bestelluebersicht(kw: $kw, year: $year) {
    date
    bestellungen { tblMenueId anzahlAusgegeben ausgabedatum }
  }
}
"""

QUERY_MESSAGES = """
query MensaMaxMessages {
  meineMitteilungen { id ueberschrift renderedText text createDate vonMirGelesen }
}
"""

QUERY_BOOKINGS = """
query MensaMaxBookings($input: BookingRecordsInput!) {
  bookingRecords(bookingRecordsInput: $input) {
    bookingRecordsByDate(first: 500) {
      nodes { date bookingRecords { amount type purpose } }
    }
  }
}
"""

MUTATION_ORDER = """
mutation MensaMaxOrder($menueId: ID, $anzahl: Int, $token: String!) {
  meinEssenBestellen(menueId: $menueId, anzahl: $anzahl, idempotencyToken: $token) {
    error message trace
  }
}
"""

MUTATION_CANCEL = """
mutation MensaMaxCancel($menueId: ID, $anzahl: Int) {
  meinEssenAbbestellen(menueId: $menueId, anzahl: $anzahl) {
    error message trace
  }
}
"""

MUTATION_MESSAGE_READ = """
mutation MensaMaxMessageRead($id: ID) {
  mitteilungAlsGelesenMarkieren(mitteilungId: $id) { id }
}
"""

_SCRIPT_REDIRECT = re.compile(
    r"location(?:\.href)?\s*=\s*['\"]([^'\"]+)['\"]", re.IGNORECASE
)

_DEFAULT_FIELDS = {
    "project": "tbxProjekt",
    "facility": "tbxEinrichtung",
    "username": "tbxBenutzername",
    "password": "tbxKennwort",
}

_JWT = re.compile(r"eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+")


def _token_in_page(html: str) -> str | None:
    """Return the token a login answer stores with a script, if any."""
    position = html.find(TOKEN_COOKIE)
    if position >= 0 and (match := _JWT.search(html, position)):
        return match.group(0)
    match = _JWT.search(html)
    return match.group(0) if match else None


_TITLE = re.compile(r"<title[^>]*>([^<]*)</title>", re.IGNORECASE)

_AUTH_HINTS = ("auth", "not authorized", "nicht angemeldet", "unauthorized")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def parse_datetime(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp of the API."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        _LOGGER.debug("Unparseable timestamp %s", value)
        return None


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _names(items: list[dict[str, Any]] | None) -> list[str]:
    return [
        item["bezeichnung"].strip()
        for item in items or []
        if item and item.get("bezeichnung")
    ]


def token_expiry(token: str) -> datetime | None:
    """Return the expiry time stored in the JWT, without verifying it."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        return datetime.fromtimestamp(int(claims["exp"])).astimezone()
    except (IndexError, KeyError, ValueError, TypeError):
        return None


class _FormParser(HTMLParser):
    """Collect the inputs of the login form and any visible error text.

    ASP.NET may prefix field names (``ctl00$main$tbxKennwort``), so the fields
    are found by the end of their name or id.
    """

    FIELDS = {
        "project": ("tbxprojekt", "projekt"),
        "facility": ("tbxeinrichtung", "einrichtung"),
        "username": ("tbxbenutzername", "benutzername", "username", "login"),
        "password": ("tbxkennwort", "kennwort", "passwort", "password"),
    }

    def __init__(self) -> None:
        super().__init__()
        self.inputs: dict[str, str] = {}
        self.fields: dict[str, str] = {}
        self.submit: tuple[str, str] | None = None
        self.names: list[str] = []
        self.errors: list[str] = []
        self._capture_error = 0

    @property
    def has_check_step(self) -> bool:
        """Return True if the page has the hidden browser check."""
        return "hdfCheck" in self.inputs and "btnCheck:submit" in self.names

    @property
    def has_login_form(self) -> bool:
        """Return True if a password field was found."""
        return "password" in self.fields

    def _match(self, name: str, ident: str, kind: str) -> str | None:
        keys = (name.lower().rsplit("$", 1)[-1], ident.lower().rsplit("_", 1)[-1])
        if kind == "password":
            return "password"
        for key_name, suffixes in self.FIELDS.items():
            if any(key.endswith(suffix) for key in keys for suffix in suffixes):
                return key_name
        return None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = {key: value or "" for key, value in attrs}
        if tag == "input" and attr.get("name"):
            name = attr["name"]
            kind = attr.get("type", "text").lower()
            self.names.append(f"{name}:{kind}")
            if kind in ("hidden", "text", "password", "email"):
                self.inputs[name] = attr.get("value", "")
                if kind != "hidden" and (
                    key_name := self._match(name, attr.get("id", ""), kind)
                ):
                    self.fields.setdefault(key_name, name)
            elif (
                kind == "submit"
                and self.submit is None
                and (
                    "login" in name.lower() or "anmeld" in attr.get("value", "").lower()
                )
            ):
                self.submit = (name, attr.get("value", ""))
        marker = f"{attr.get('class', '')} {attr.get('id', '')}".lower()
        if tag in ("span", "div", "p", "label") and any(
            hint in marker
            for hint in ("error", "fehler", "meldung", "alert", "warn", "message")
        ):
            self._capture_error += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("span", "div", "p", "label") and self._capture_error:
            self._capture_error -= 1

    def handle_data(self, data: str) -> None:
        if self._capture_error and data.strip():
            self.errors.append(data.strip())


class _TextParser(HTMLParser):
    """Collect the visible text of a page (no scripts, styles or inputs)."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "noscript", "title"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "title") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip and (text := " ".join(data.split())):
            self.parts.append(text)


def visible_text(html: str, limit: int = 600) -> str:
    """Return the visible text of a page, shortened."""
    parser = _TextParser()
    parser.feed(html)
    text = " | ".join(parser.parts)
    return text[:limit]


def _parse_form(html: str) -> _FormParser:
    parser = _FormParser()
    parser.feed(html)
    return parser


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------


class MensaMaxClient:
    """Client for one MensaMax account."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        project: str,
        facility: str,
        username: str,
        password: str,
    ) -> None:
        """Initialise the client.

        The session must have its own cookie jar: the login is kept in it.
        """
        self._session = session
        host = host.strip().rstrip("/")
        # A full URL is accepted for tests and unusual installations.
        self._base = (
            URL(host) if "://" in host else URL.build(scheme="https", host=host)
        )
        self._project = project.strip()
        self._facility = facility.strip()
        self._username = username.strip()
        self._password = password
        self._token_expiry: datetime | None = None
        self._login_lock = asyncio.Lock()
        self.person_id: str | None = None

    # -- authentication ----------------------------------------------------

    @property
    def _token(self) -> str | None:
        cookies = self._session.cookie_jar.filter_cookies(self._base)
        cookie = cookies.get(TOKEN_COOKIE)
        return cookie.value if cookie else None

    def _token_valid(self) -> bool:
        if not self._token:
            return False
        if self._token_expiry is None:
            return True
        return datetime.now().astimezone() < self._token_expiry - TOKEN_REFRESH_MARGIN

    async def login(self) -> None:
        """Log in through the portal's login form."""
        async with self._login_lock:
            await self._login()

    async def _login(self) -> None:
        login_url = self._base / "Login.aspx"
        self._session.cookie_jar.clear_domain(self._base.host or "")
        page = await self._request_text("GET", login_url)
        form = _parse_form(page)
        trace = [f"first page fields: {len(form.names)}"]
        if form.has_check_step:
            # In a browser a script sets hdfCheck and posts the page back once
            # before the login is accepted; do the same.
            data = dict(form.inputs)
            data["hdfCheck"] = "True"
            data["btnCheck"] = ""
            page = await self._request_text("POST", login_url, data=data)
            form = _parse_form(page)
            trace.append(
                "check step done, fields: "
                + ",".join(name.split(":")[0] for name in form.names)
            )
        if not form.has_login_form:
            title = _TITLE.search(page)
            raise MensaMaxConnectionError(
                "Login page has an unexpected layout"
                f" ({title.group(1).strip() if title else len(page)};"
                f" fields: {', '.join(form.names) or 'none'})"
            )

        data = dict(form.inputs)
        values = {
            "project": self._project,
            "facility": self._facility,
            "username": self._username,
            "password": self._password,
        }
        for key_name, value in values.items():
            # The server reads the tbx… names; the page may render other names
            # (projekt, kennwort, …) depending on the client. Send both.
            data[_DEFAULT_FIELDS[key_name]] = value
            data[form.fields.get(key_name, _DEFAULT_FIELDS[key_name])] = value
        submit_name, submit_value = form.submit or ("btnLogin", "Anmelden")
        data[submit_name] = submit_value or "Anmelden"
        data.setdefault("hdfLanguage", "german")
        response = await self._request_text("POST", login_url, data=data)
        answer = _parse_form(response)
        if not self._token and (token := _token_in_page(response)):
            # After a successful login the portal answers with the login page
            # plus a script that stores the token as cookie and forwards.
            _LOGGER.debug("Token found in the login answer")
            self._session.cookie_jar.update_cookies(
                {TOKEN_COOKIE: token}, response_url=self._base
            )
            await self._follow_script_redirect(response, login_url)
        elif not self._token and not answer.has_login_form:
            # The portal may forward with JavaScript; the token can be set there.
            await self._follow_script_redirect(response, login_url)

        if not self._token:
            if answer.errors:
                reason = "; ".join(answer.errors)
            elif answer.has_login_form:
                reason = (
                    "login form shown again"
                    f" (redirect script: {'yes' if _SCRIPT_REDIRECT.search(response) else 'no'},"
                    f" {TOKEN_COOKIE} mentioned: {'yes' if TOKEN_COOKIE in response else 'no'})"
                )
            else:
                cookies = self._session.cookie_jar.filter_cookies(self._base)
                reason = f"no token received (cookies: {', '.join(cookies) or 'none'})"
            cookies = ", ".join(self._session.cookie_jar.filter_cookies(self._base))
            _LOGGER.warning(
                "MensaMax login refused (%s). Steps: %s. Posted: %s. Cookies: %s."
                " Page text: %s",
                reason,
                "; ".join(trace),
                ",".join(k for k in data if not k.startswith("__")),
                cookies or "none",
                visible_text(response),
            )
            raise MensaMaxAuthError(f"Login failed: {reason}")

        self._token_expiry = token_expiry(self._token or "")
        _LOGGER.debug("Logged in, token valid until %s", self._token_expiry)

    async def _follow_script_redirect(self, html: str, base: URL) -> None:
        match = _SCRIPT_REDIRECT.search(html)
        target = base.join(URL(match.group(1))) if match else None
        if target is None or target.host != self._base.host:
            target = self._base / "mensamax" / "index.aspx"
        _LOGGER.debug("Following login redirect to %s", target.path)
        await self._request_text("GET", target)

    async def _ensure_login(self) -> None:
        if not self._token_valid():
            async with self._login_lock:
                if not self._token_valid():
                    await self._login()

    # -- transport ---------------------------------------------------------

    async def _request_text(self, method: str, url: URL, **kwargs: Any) -> str:
        try:
            async with self._session.request(
                method,
                url,
                timeout=DEFAULT_TIMEOUT,
                headers={
                    **BROWSER_HEADERS,
                    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                },
                **kwargs,
            ) as resp:
                if resp.status >= 500:
                    raise MensaMaxConnectionError(f"Server error {resp.status}")
                if resp.status >= 400:
                    raise MensaMaxConnectionError(f"HTTP {resp.status} for {url.path}")
                return await resp.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise MensaMaxConnectionError(str(err)) from err

    async def _graphql_once(
        self, query: str, variables: dict[str, Any] | None
    ) -> dict[str, Any]:
        url = self._base / "graphql" / ""
        try:
            async with self._session.post(
                url,
                json={"query": query, "variables": variables or {}},
                timeout=DEFAULT_TIMEOUT,
                headers={
                    **BROWSER_HEADERS,
                    "Accept": "application/json",
                    "Origin": str(self._base),
                    "Referer": str(self._base / "mensamax" / ""),
                },
            ) as resp:
                if resp.status in (401, 403):
                    raise MensaMaxAuthError(f"HTTP {resp.status}")
                if resp.status >= 400:
                    raise MensaMaxConnectionError(f"HTTP {resp.status} from GraphQL")
                payload = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise MensaMaxConnectionError(str(err)) from err

        if errors := payload.get("errors"):
            text = "; ".join(str(e.get("message", e)) for e in errors)
            codes = " ".join(
                str((e.get("extensions") or {}).get("code", "")) for e in errors
            )
            if any(hint in f"{text} {codes}".lower() for hint in _AUTH_HINTS):
                raise MensaMaxAuthError(text)
            raise MensaMaxConnectionError(f"GraphQL error: {text}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise MensaMaxConnectionError("GraphQL answer without data")
        return data

    async def graphql(
        self, query: str, variables: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Run a GraphQL document, logging in again once if needed."""
        await self._ensure_login()
        try:
            return await self._graphql_once(query, variables)
        except MensaMaxAuthError:
            _LOGGER.debug("Session rejected, logging in again")
            async with self._login_lock:
                await self._login()
            return await self._graphql_once(query, variables)

    # -- reading -----------------------------------------------------------

    async def get_account(self) -> tuple[Account, Balance]:
        """Return the signed-in person and the balance."""
        data = await self.graphql(QUERY_ACCOUNT)
        me = data.get("meineDaten") or {}
        person = me.get("angemeldetePerson") or {}
        konto = data.get("meinKontostand") or {}
        self.person_id = str(me.get("personId") or "")
        if not self.person_id:
            raise MensaMaxConnectionError("No person in account data")
        account = Account(
            person_id=self.person_id,
            first_name=(person.get("vorname") or "").strip(),
            unread_messages=int(me.get("ungeleseneMitteilungen") or 0),
        )
        balance = Balance(
            current=_to_float(konto.get("gesamtKontostandAktuell")),
            including_orders=_to_float(konto.get("gesamtKontostandZukunft")),
        )
        return account, balance

    async def get_meal_plan(self, start: date, end: date) -> dict[date, MealDay]:
        """Return the menu plan from start to end (both included)."""
        data = await self.graphql(
            QUERY_MEAL_PLAN,
            {
                "von": f"{start.isoformat()}T00:00:00",
                "bis": f"{end.isoformat()}T23:59:59",
            },
        )
        days: dict[date, MealDay] = {}
        for raw_day in data.get("meinSpeiseplan") or []:
            day_dt = parse_datetime(raw_day.get("datum"))
            if day_dt is None:
                continue
            settings = raw_day.get("speiseplanEinstellungen") or {}
            meals = [
                meal
                for raw in raw_day.get("menues") or []
                if raw and (meal := self._parse_meal(raw, day_dt.date()))
            ]
            meals.sort(key=lambda meal: (meal.position, meal.id))
            days[day_dt.date()] = MealDay(
                day=day_dt.date(),
                meals=meals,
                message=(raw_day.get("message") or "").strip() or None,
                self_order_allowed=settings.get("erlaubeSelbstBestellung") is not False,
                self_cancel_allowed=settings.get("erlaubeSelbstAbbestellung")
                is not False,
            )
        return days

    @staticmethod
    def _parse_meal(raw: dict[str, Any], day: date) -> Meal | None:
        if raw.get("meinSpeiseplanShow") is False:
            return None
        group = raw.get("menuegruppe") or {}
        order = raw.get("meineBestellung") or {}
        deadlines = raw.get("fristen") or {}
        mains = raw.get("hauptspeisen") or []
        first = mains[0] if mains and mains[0] else {}
        return Meal(
            id=int(raw["id"]),
            day=day,
            menu_name=(group.get("bezeichnung") or "").strip()
            or f"Menü {raw.get('reihenfolge')}",
            position=int(raw.get("reihenfolge") or 0),
            starters=_names(raw.get("vorspeisen")),
            main_courses=_names(mains),
            desserts=_names(raw.get("nachspeisen")),
            vegetarian=bool(mains) and all(m and m.get("vegetarisch") for m in mains),
            price=_to_float(raw.get("meinPreis")),
            max_quantity=int(raw.get("meineMaxBestellbareMenge") or 0),
            ordered_quantity=int(order.get("anzahl") or 0),
            issued_quantity=int(order.get("anzahlAusgegeben") or 0),
            order_deadline=parse_datetime(deadlines.get("bestellungBis")),
            cancel_deadline=parse_datetime(deadlines.get("abbestellungBis")),
            dish_id=int(first["id"]) if first.get("id") else None,
        )

    async def get_pickups(self, day: date) -> dict[date, Pickup]:
        """Return when the meals of the week containing day were handed out."""
        year, week, _ = day.isocalendar()
        data = await self.graphql(QUERY_ORDER_OVERVIEW, {"kw": week, "year": year})
        pickups: dict[date, Pickup] = {}
        for entry in data.get("bestelluebersicht") or []:
            entry_dt = parse_datetime(entry.get("date"))
            if entry_dt is None:
                continue
            for order in entry.get("bestellungen") or []:
                if not order:
                    continue
                pickups[entry_dt.date()] = Pickup(
                    menu_id=int(order.get("tblMenueId") or 0),
                    day=entry_dt.date(),
                    issued_at=parse_datetime(order.get("ausgabedatum")),
                )
        return pickups

    async def get_messages(self) -> list[Message]:
        """Return all messages, newest first."""
        data = await self.graphql(QUERY_MESSAGES)
        messages = [
            Message(
                id=int(raw["id"]),
                title=(raw.get("ueberschrift") or "").strip(),
                text=(raw.get("renderedText") or raw.get("text") or "").strip(),
                created=parse_datetime(raw.get("createDate")),
                read=parse_datetime(raw.get("vonMirGelesen")),
            )
            for raw in data.get("meineMitteilungen") or []
            if raw and raw.get("id") is not None
        ]
        messages.sort(
            key=lambda m: (m.created or datetime.min.astimezone(), m.id), reverse=True
        )
        return messages

    async def get_bookings(self, start: date, end: date) -> list[Booking]:
        """Return the bookings from start to end (both included)."""
        data = await self.graphql(
            QUERY_BOOKINGS,
            {
                "input": {
                    "from": f"{start.isoformat()}T00:00:00",
                    "until": f"{end.isoformat()}T23:59:59",
                }
            },
        )
        bookings: list[Booking] = []
        for account in data.get("bookingRecords") or []:
            connection = (account or {}).get("bookingRecordsByDate") or {}
            for node in connection.get("nodes") or []:
                node_dt = parse_datetime((node or {}).get("date"))
                if node_dt is None:
                    continue
                for record in node.get("bookingRecords") or []:
                    amount = _to_float((record or {}).get("amount"))
                    if amount is None:
                        continue
                    bookings.append(
                        Booking(
                            day=node_dt.date(),
                            amount=amount,
                            type=str(record.get("type") or ""),
                            purpose=(record.get("purpose") or "").strip(),
                        )
                    )
        bookings.sort(key=lambda b: b.day, reverse=True)
        return bookings

    # -- writing -----------------------------------------------------------

    async def order_meal(self, meal_id: int, quantity: int = 1) -> None:
        """Order a meal."""
        data = await self.graphql(
            MUTATION_ORDER,
            {"menueId": str(meal_id), "anzahl": quantity, "token": str(uuid.uuid4())},
        )
        self._check_answer(data.get("meinEssenBestellen"))

    async def cancel_meal(self, meal_id: int, quantity: int = 1) -> None:
        """Cancel an ordered meal of the logged-in person.

        If the portal refuses the cancel request, setting the order to a
        quantity of zero is tried as a second way.
        """
        data = await self.graphql(
            MUTATION_CANCEL, {"menueId": str(meal_id), "anzahl": quantity}
        )
        try:
            self._check_answer(data.get("meinEssenAbbestellen"))
        except MensaMaxOrderError as err:
            _LOGGER.warning(
                "Cancelling menu %s was refused (%s), setting it to zero instead",
                meal_id,
                err,
            )
            data = await self.graphql(
                MUTATION_ORDER,
                {"menueId": str(meal_id), "anzahl": 0, "token": str(uuid.uuid4())},
            )
            try:
                self._check_answer(data.get("meinEssenBestellen"))
            except MensaMaxOrderError:
                raise err from None

    async def mark_message_read(self, message_id: int) -> None:
        """Mark a message as read."""
        await self.graphql(MUTATION_MESSAGE_READ, {"id": str(message_id)})

    @staticmethod
    def _check_answer(answer: dict[str, Any] | None) -> None:
        if answer is None:
            raise MensaMaxOrderError("Empty answer")
        if answer.get("error"):
            if answer.get("trace"):
                _LOGGER.warning(
                    "MensaMax refused (%s). Trace: %s",
                    answer.get("message"),
                    str(answer["trace"])[:3000],
                )
            raise MensaMaxOrderError(answer.get("message") or "Refused by MensaMax")
