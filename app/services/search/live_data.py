from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
from pydantic import BaseModel

from app.services.disclosure import (
    Destination,
    DisclosureBlocked,
    Label,
    Labeled,
    label_of,
    to_json,
)
from app.services.disclosure.egress import EgressTransportError, request
from app.services.search import places
from app.services.search.query_guard import QueryGuard

#: People living in a place from which on its name alone is taken to mean it.
_WELL_KNOWN = 100_000


class LiveDataError(RuntimeError):
    """A safe, user-presentable structured live-data failure."""


class _LiveDataClient:
    #: Where the answer comes from, as the person is told when it cannot be reached.
    source = "the service"

    def __init__(self, *, timeout_seconds: float = 8.0, source_label: Label | None = None):
        self.timeout_seconds = timeout_seconds
        self.source_label = label_of(source_label)

    def _get(self, url, *, params, headers, timeout):
        envelope = Labeled({
            "method": "GET", "url": url, "params": params, "headers": headers,
        }, self.source_label)
        try:
            # This public-only capability has no grant path. Private parameters
            # need a separate approved operation; a configured provider is not consent.
            return request(envelope, Destination("live-data"), timeout=timeout).value
        except DisclosureBlocked:
            raise LiveDataError(
                "I did not look this up, because it would send something private to the internet."
            ) from None
        except EgressTransportError:
            raise LiveDataError(
                f"I could not reach {self.source}. Check your internet connection, then try again."
            ) from None


class CurrencyQuote(BaseModel):
    source_label_json: str | None = None
    amount: Decimal
    from_currency: str
    to_currency: str
    rate: Decimal
    converted_amount: Decimal
    reference_date: str
    provider: str = "Frankfurter"
    source_url: str = "https://frankfurter.dev/"


def degrees(celsius: Decimal | None, home: str | None = None) -> str:
    """A temperature as people at home read it: Fahrenheit first in the United States."""

    if home == "US" and celsius is not None:
        return f"{round(celsius * 9 / 5 + 32)}°F ({celsius}°C)"
    return f"{celsius}°C"


#: Weather codes of snow, and of anything that falls.
_SNOW = {71, 73, 75, 77, 85, 86}
_WET = frozenset(range(51, 100))


class _OfADay(BaseModel):
    weather_code: int
    rain_chance: Decimal | None = None

    @property
    def snow(self) -> bool:
        return self.weather_code in _SNOW

    @property
    def wet(self) -> bool:
        return self.weather_code in _WET


class _Somewhere(BaseModel):
    location: str
    region: str | None = None
    country: str | None = None

    @property
    def place(self) -> str:
        words = (self.location, self.region, self.country)
        return ", ".join(dict.fromkeys(word for word in words if word))


class WeatherReport(_Somewhere, _OfADay):
    source_label_json: str | None = None
    latitude: float
    longitude: float
    timezone: str
    observed_at: str
    temperature_c: Decimal
    apparent_temperature_c: Decimal | None = None
    condition: str
    wind_speed_kmh: Decimal | None = None
    min_c: Decimal | None = None
    max_c: Decimal | None = None
    provider: str = "Open-Meteo"
    source_url: str = "https://open-meteo.com/"

    @property
    def measured(self) -> str:
        try:
            at = datetime.fromisoformat(self.observed_at)
        except ValueError:
            return f"{self.observed_at} ({self.timezone})"
        return f"{at.hour % 12 or 12}:{at:%M %p} ({self.timezone})"


class DayAhead(_OfADay):
    day: date
    min_c: Decimal
    max_c: Decimal
    condition: str
    sunrise: datetime | None = None
    sunset: datetime | None = None


class WeatherForecast(_Somewhere):
    source_label_json: str | None = None
    latitude: float
    longitude: float
    timezone: str
    days: list[DayAhead]
    provider: str = "Open-Meteo"
    source_url: str = "https://open-meteo.com/"


class LocalDateTimeResult(BaseModel):
    timezone: str
    locale: str
    instant: datetime
    answer: str
    response_kind: str = "local_datetime"
    used_web: bool = False


class FrankfurterClient(_LiveDataClient):
    source = "the exchange rates"
    endpoint = "https://api.frankfurter.dev/v1/latest"

    def convert(
        self,
        amount: Decimal | str | int,
        from_currency: str,
        to_currency: str,
    ) -> CurrencyQuote:
        parsed_amount = self._amount(amount)
        base = self._currency(from_currency)
        quote = self._currency(to_currency)
        if base == quote:
            return CurrencyQuote(
                source_label_json=to_json(self.source_label),
                amount=parsed_amount,
                from_currency=base,
                to_currency=quote,
                rate=Decimal("1"),
                converted_amount=parsed_amount,
                reference_date=datetime.now(UTC).date().isoformat(),
            )
        try:
            response = self._get(
                self.endpoint,
                params={"base": base, "symbols": quote},
                headers={"Accept": "application/json"},
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
            rate = Decimal(str(payload["rates"][quote]))
            reference_date = str(payload["date"])
        except (
            requests.RequestException,
            KeyError,
            TypeError,
            ValueError,
            InvalidOperation,
        ) as exc:
            raise LiveDataError("I could not read the exchange rates. Try again later.") from exc
        if rate <= 0:
            raise LiveDataError("I could not read the exchange rates. Try again later.")
        return CurrencyQuote(
            source_label_json=to_json(self.source_label),
            amount=parsed_amount,
            from_currency=base,
            to_currency=quote,
            rate=rate,
            converted_amount=parsed_amount * rate,
            reference_date=reference_date,
        )

    @staticmethod
    def _currency(value: str) -> str:
        code = value.strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", code):
            raise ValueError("Currency codes must contain exactly three letters.")
        return code

    @staticmethod
    def _amount(value: Decimal | str | int) -> Decimal:
        try:
            amount = value if isinstance(value, Decimal) else Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError("Amount must be a valid decimal number.") from exc
        if not amount.is_finite() or amount < 0:
            raise ValueError("Amount must be a finite, non-negative number.")
        return amount


class OpenMeteoClient(_LiveDataClient):
    geocoding_endpoint = "https://geocoding-api.open-meteo.com/v1/search"
    forecast_endpoint = "https://api.open-meteo.com/v1/forecast"
    source = "the weather service"

    def __init__(
        self,
        *,
        source_label: Label | None = None,
        home: str | None = None,
        meant: Callable[[str], places.Meant | None] | None = None,
    ) -> None:
        """``home`` is the person's own country, ``meant`` what the chat model takes a name for."""

        super().__init__(source_label=source_label)
        self.home = home
        self.meant = meant

    def _look_up(self, name: str, language: str, country: str | None = None) -> list[dict]:
        if QueryGuard().refuses(name):
            raise LiveDataError("That may hold a password or a key, so I did not look it up.")
        params = {"name": name, "count": 10, "language": language, "format": "json"}
        response = self._get(
            self.geocoding_endpoint,
            params=params | ({"countryCode": country} if country else {}),
            headers={"Accept": "application/json"},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        return response.json().get("results") or []

    def find_place(self, name: str, *, locale: str = "en") -> tuple[dict | None, bool]:
        """The place a name means, and whether that is certain.

        The map also answers with names that only look alike: Genoa for Goa, a village in
        Finland for Kerala. So its first answer counts only for a well-known place of just
        this name. Otherwise the chat model says which city and country it is, and the map
        is asked for that. A town in the person's own country comes before a larger one of
        the same name, unless that one is far larger.
        """

        language = locale.split("-", 1)[0].lower()
        if not re.fullmatch(r"[a-z]{2}", language):
            language = "en"
        found = self._look_up(name, language)
        if "," in name and found:
            return found[0], True  # "Paris, Texas": the map knows what follows the comma
        same = sorted(
            (place for place in found if places.key(str(place.get("name"))) == places.key(name)),
            key=lambda place: -(place.get("population") or 0),
        )
        most = (same[0].get("population") or 0) if same else 0
        own = next((place for place in same if place.get("country_code") == self.home), None)
        if own is not None and (own.get("population") or 0) * 10 >= most:
            same, most = [own], own.get("population") or 0
        kind = str(same[0].get("feature_code")) if same else ""
        # Of a whole country the map gives the middle, where often nobody lives.
        if same and kind[:3] != "PCL" and (most >= _WELL_KNOWN or kind == "PPLC"):
            return same[0], True
        said = self.meant(name) if self.meant is not None else None
        if said is None:
            # "USA" is no village in Japan, whatever the map says.
            own_name = not places.known_country(name) or kind[:3] == "PCL"
            return (same or found or [None])[0] if own_name else None, False
        for town in said.towns:
            there = [
                place for place in self._look_up(town, language, said.country)
                if places.key(str(place.get("name"))) == places.key(town)
                or (place.get("population") or 0) >= _WELL_KNOWN  # its other name: Vizag
            ]
            # A village can have the name of the town that is meant, in another state.
            there.sort(key=lambda place: (
                places.key(str(place.get("admin1"))) != places.key(said.region),
                -(place.get("population") or 0),
            ))  # fmt: skip
            if there and (
                there[0].get("population")
                or places.key(str(there[0].get("admin1"))) == places.key(said.region)
            ):
                return there[0], True
        return None, False  # rather none than one that is known to be another

    def current_weather(
        self,
        location: str,
        *,
        locale: str = "en",
        timezone: str = "auto",
    ) -> WeatherReport:
        cleaned_location = " ".join(location.split()).strip()
        if not cleaned_location or len(cleaned_location) > 100:
            raise ValueError("Location must contain between 1 and 100 characters.")
        try:
            place, _ = self.find_place(cleaned_location, locale=locale)
            if place is None:
                raise LiveDataError(
                    f"I could not find {cleaned_location} on the weather map. "
                    "Try the name of a larger town nearby."
                )
            latitude = float(place["latitude"])
            longitude = float(place["longitude"])

            forecast_response = self._get(
                self.forecast_endpoint,
                params={
                    "latitude": latitude,
                    "longitude": longitude,
                    "current": ("temperature_2m,apparent_temperature,weather_code,wind_speed_10m"),
                    "daily": (
                        "temperature_2m_max,temperature_2m_min,precipitation_probability_max"
                    ),
                    "forecast_days": 1,
                    "temperature_unit": "celsius",
                    "wind_speed_unit": "kmh",
                    "timezone": timezone,
                },
                headers={"Accept": "application/json"},
                timeout=self.timeout_seconds,
            )
            forecast_response.raise_for_status()
            forecast_payload = forecast_response.json()
            current = forecast_payload["current"]
            code = int(current["weather_code"])
            today = {
                name: self._optional_decimal(next(iter(rows or ()), None))
                for name, rows in (forecast_payload.get("daily") or {}).items()
                if name != "time"
            }
            return WeatherReport(
                source_label_json=to_json(self.source_label),
                location=str(place.get("name") or cleaned_location),
                region=_region(place, cleaned_location),
                country=place.get("country"),
                latitude=latitude,
                longitude=longitude,
                timezone=str(forecast_payload.get("timezone") or timezone),
                observed_at=str(current["time"]),
                temperature_c=Decimal(str(current["temperature_2m"])),
                apparent_temperature_c=self._optional_decimal(current.get("apparent_temperature")),
                condition=_weather_condition(code),
                weather_code=code,
                wind_speed_kmh=self._optional_decimal(current.get("wind_speed_10m")),
                min_c=today.get("temperature_2m_min"),
                max_c=today.get("temperature_2m_max"),
                rain_chance=today.get("precipitation_probability_max"),
            )
        except LiveDataError:
            raise
        except (
            requests.RequestException,
            KeyError,
            TypeError,
            ValueError,
            InvalidOperation,
        ) as exc:
            raise LiveDataError("I could not read the weather just now. Try again later.") from exc

    def days_ahead(
        self, location: str, first: date, last: date, *, locale: str = "en"
    ) -> WeatherForecast:
        """Every day from ``first`` to ``last``, as the calendar at that place has them."""

        cleaned_location = " ".join(location.split()).strip()
        if not cleaned_location or len(cleaned_location) > 100:
            raise ValueError("Location must contain between 1 and 100 characters.")
        try:
            place, _ = self.find_place(cleaned_location, locale=locale)
            if place is None:
                raise LiveDataError(
                    f"I could not find {cleaned_location} on the weather map. "
                    "Try the name of a larger town nearby."
                )
            latitude = float(place["latitude"])
            longitude = float(place["longitude"])
            response = self._get(
                self.forecast_endpoint,
                params={
                    "latitude": latitude,
                    "longitude": longitude,
                    "daily": (
                        "weather_code,temperature_2m_max,temperature_2m_min,"
                        "precipitation_probability_max,sunrise,sunset"
                    ),
                    "temperature_unit": "celsius",
                    "timezone": "auto",
                    "forecast_days": 16,
                },
                headers={"Accept": "application/json"},
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
            daily = payload["daily"]
            every = [
                DayAhead(
                    day=date.fromisoformat(str(day)),
                    min_c=Decimal(str(daily["temperature_2m_min"][n])),
                    max_c=Decimal(str(daily["temperature_2m_max"][n])),
                    condition=_weather_condition(int(daily["weather_code"][n])),
                    weather_code=int(daily["weather_code"][n]),
                    rain_chance=self._optional_decimal(
                        (daily.get("precipitation_probability_max") or {n: None})[n]
                    ),
                    sunrise=_moment(daily, "sunrise", n),
                    sunset=_moment(daily, "sunset", n),
                )
                for n, day in enumerate(daily["time"])
                if daily["temperature_2m_max"][n] is not None
            ]
            # Where it is a day later already, "today" is the first day there.
            days = [day for day in every if first <= day.day <= last] or (
                every[:1] if every and last < every[0].day else []
            )
            if not days:
                raise LiveDataError(
                    "The weather can be foreseen for about two weeks. Ask again closer to that day."
                )
            return WeatherForecast(
                source_label_json=to_json(self.source_label),
                location=str(place.get("name") or cleaned_location),
                region=_region(place, cleaned_location),
                country=place.get("country"),
                latitude=latitude,
                longitude=longitude,
                timezone=str(payload.get("timezone") or ""),
                days=days,
            )
        except LiveDataError:
            raise
        except (
            requests.RequestException,
            IndexError,
            KeyError,
            TypeError,
            ValueError,
            InvalidOperation,
        ) as exc:
            raise LiveDataError("I could not read the forecast just now. Try again later.") from exc

    def clocks(self, name: str, *, locale: str = "en") -> places.Clocks | None:
        """The clock of a place the time zone data does not name, if it is certain which."""

        try:
            place, certain = self.find_place(name, locale=locale)
        except (LiveDataError, requests.RequestException, ValueError, AttributeError):
            # Without the map the country is often enough: most keep a single time.
            said = self.meant(name) if self.meant is not None else None
            land = places.country(said.country) if said is not None else None
            if land is None or len(land.times(datetime.now(UTC))) > 1:
                return None
            town = said.towns[0]
            if set(places.key(name).split()) <= set(places.key(town).split()):
                town = name  # asked for "Delhi", and not for "Old Delhi"
            return places.Clocks(f"{town}, {land.name}", land.zones[:1])
        if place is None or not certain:
            return None
        if str(place.get("feature_code")).startswith("PCL"):
            return places.country(place.get("country_code"))
        zone = str(place.get("timezone") or "")
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            return None
        words = (place.get("name"), _region(place, name), place.get("country"))
        return places.Clocks(", ".join(dict.fromkeys(str(word) for word in words if word)), (zone,))

    @staticmethod
    def _optional_decimal(value: object) -> Decimal | None:
        if value is None:
            return None
        return Decimal(str(value))


def _region(place: dict, asked: str) -> str | None:
    """The state or province, where the name alone could be taken for another place."""

    small = (place.get("population") or 0) < _WELL_KNOWN
    other = places.key(str(place.get("name"))) != places.key(asked)
    return (place.get("admin1") or None) if small or other or "," in asked else None


def resolve_timezone(
    browser_timezone: str | None,
    profile_timezone: str | None = None,
    fallback_timezone: str = "UTC",
) -> ZoneInfo:
    for candidate in (browser_timezone, profile_timezone, fallback_timezone, "UTC"):
        if not candidate:
            continue
        try:
            return ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return ZoneInfo("UTC")


def local_datetime_answer(
    query: str,
    *,
    browser_timezone: str | None = None,
    profile_timezone: str | None = None,
    fallback_timezone: str = "UTC",
    locale: str | None = None,
    now: datetime | None = None,
) -> LocalDateTimeResult:
    zone = resolve_timezone(browser_timezone, profile_timezone, fallback_timezone)
    instant = now.astimezone(zone) if now is not None else datetime.now(zone)
    normalized = query.lower()
    wants_time = bool(re.search(r"\btime\b", normalized))
    wants_date = bool(re.search(r"\b(date|day|today)\b", normalized)) or not wants_time
    # Day and hour are interpolated by hand: the ``%-d``/``%-I`` "no padding"
    # flags are a glibc extension that the C runtime on Windows rejects outright.
    date_text = f"{instant:%A, %B} {instant.day}, {instant.year}"
    time_text = f"{instant.hour % 12 or 12}:{instant:%M %p}"
    if wants_time and wants_date:
        answer = f"It is {date_text} at {time_text} ({zone.key})."
    elif wants_time:
        answer = f"It is {time_text} ({zone.key})."
    else:
        answer = f"Today is {date_text} ({zone.key})."
    return LocalDateTimeResult(
        timezone=zone.key,
        locale=locale or "en",
        instant=instant,
        answer=answer,
    )


def clock_there_answer(
    query: str,
    location: str,
    *,
    timezone: str | None,
    client: OpenMeteoClient,
    locale: str | None = None,
    fallback_timezone: str = "UTC",
    now: datetime | None = None,
) -> tuple[str, bool] | None:
    """What the clock shows in another place, and whether it is complete: a country with many
    times is asked about. ``None`` if it is not certain which place is meant."""

    instant = now or datetime.now(UTC)
    home = resolve_timezone(timezone, None, fallback_timezone)
    date_only = re.search(r"\btime\b", query, re.IGNORECASE) is None and re.search(
        r"\b(?:date|day)\b", query, re.IGNORECASE
    ) is not None

    def clocks_of(name: str) -> places.Clocks | None:
        if name.casefold() == "here":
            return places.Clocks(places.YOUR_OWN, (home.key,))
        found = places.known(name)
        if found is None:
            return client.clocks(name, locale=locale or "en")
        return places.Clocks(name, found.zones) if name != name.lower() else found

    apart = places.apart(query)
    if apart is not None:
        here, there = clocks_of(apart.here), clocks_of(apart.there)
        line = places.told_apart(here, there, instant) if here and there else None
        return (line, True) if line is not None else None
    asked = places.between(query)
    if asked is not None:
        here, there = clocks_of(asked.here), clocks_of(asked.there)
        if here is None or there is None:
            return None
        line = places.told_between(asked, here, there, instant)
        return (line, True) if line is not None else None
    said: list[str] = []
    complete = True
    for name in places.several(location):
        clocks = clocks_of(name)
        if clocks is None:
            return None
        line = places.told(clocks, instant, home, date_only=date_only)
        if line is None:
            complete = False
            line = f"{clocks.name} has several time zones. Which city do you mean?"
        said.append(line)
    return (" ".join(said), complete) if said else None


def _moment(daily: dict[str, Any], name: str, n: int) -> datetime | None:
    try:
        return datetime.fromisoformat(str(daily[name][n]))
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def _weather_condition(code: int) -> str:
    """In words that go on after "with"."""

    conditions: dict[int, str] = {
        0: "a clear sky",
        1: "a mostly clear sky",
        2: "some clouds",
        3: "an overcast sky",
        45: "fog",
        48: "freezing fog",
        51: "light drizzle",
        53: "drizzle",
        55: "heavy drizzle",
        56: "light freezing drizzle",
        57: "heavy freezing drizzle",
        61: "light rain",
        63: "rain",
        65: "heavy rain",
        66: "light freezing rain",
        67: "heavy freezing rain",
        71: "light snow",
        73: "snow",
        75: "heavy snow",
        77: "snow grains",
        80: "light rain showers",
        81: "rain showers",
        82: "violent rain showers",
        85: "light snow showers",
        86: "heavy snow showers",
        95: "a thunderstorm",
        96: "a thunderstorm with some hail",
        99: "a thunderstorm with heavy hail",
    }
    return conditions.get(code, "weather the service has no name for")
