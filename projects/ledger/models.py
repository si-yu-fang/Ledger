import math
import re
from datetime import date, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import AfterValidator, BaseModel, BeforeValidator, model_validator


def words(label, most=80):
    def check(value):
        value = str(value or "").strip()
        if not 1 <= len(value) <= most:
            raise ValueError(f"{label} must be 1 to {most} characters")
        return value
    return Annotated[str, BeforeValidator(check)]


def matches(pattern, message):
    def check(value):
        if not isinstance(value, str) or not re.fullmatch(pattern, value, re.ASCII):
            raise ValueError(message)
        return value
    return Annotated[str, BeforeValidator(check)]


def is_zone(value):
    try:
        ZoneInfo(value)
    except Exception:
        raise ValueError(f"Unknown time zone: {value}") from None
    return value


def is_date(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
    except (TypeError, ValueError):
        raise ValueError("Start date is not valid") from None


def is_time(value):
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d\.\d{3})?", value, re.ASCII) and datetime.fromisoformat(value).year >= 1900:
            return datetime.fromisoformat(value).isoformat(timespec="milliseconds")
    except (TypeError, ValueError):
        pass
    raise ValueError("Enter a date and time")


def number(message, least, below, whole=False):
    def check(value):
        kinds = int if whole else (int, float)
        if isinstance(value, bool) or not isinstance(value, kinds) or not math.isfinite(value) or not least <= value < below:
            raise ValueError(message)
        return value
    return Annotated[int if whole else float, BeforeValidator(check)]


def clean_email(value):
    return str(value or "").strip().lower()


def is_email(value):
    return len(value) < 200 and re.fullmatch(r"[^\s@<>,;\"]+@[^\s@<>,;\"]+\.[^\s@<>,;\"]+", value) is not None


def valid_email(value):
    if not is_email(value):
        raise ValueError("Enter a valid email address")
    return value


Email = Annotated[str, BeforeValidator(clean_email), AfterValidator(valid_email)]
Currency = matches(r"[A-Z]{3}", "Choose a currency")
Zone = Annotated[words("Time zone"), AfterValidator(is_zone)]
StartDate = Annotated[date | None, BeforeValidator(is_date)]


class SignIn(BaseModel):
    email: Email


class Code(SignIn):
    code: Annotated[str, BeforeValidator(lambda v: str(v or "").strip())]


Shares = dict[str, number("Enter shares from 0 to 1000", 0, 1000.001)]


class Category(BaseModel):
    name: words("Category name", 40)
    split: dict[str, float] | None = None
    shares: Shares | None = None


class Member(BaseModel):
    id: str | None = None
    name: words("Each person's name", 40)
    email: Annotated[str, BeforeValidator(clean_email)] = ""

    @model_validator(mode="after")
    def check(self):
        if self.email and not is_email(self.email):
            raise ValueError(f"{self.name}'s email is not valid")
        return self


class Start(BaseModel):
    start_date: StartDate = None


class BookChange(Start):
    name: words("Name")
    currency: Currency
    home_tz: Zone
    categories: list[Category]
    members: list[Member]
    removed: list[str] = []

    @model_validator(mode="after")
    def check(self):
        if not 1 <= len(self.members) <= 30:
            raise ValueError("Add at least one person" if not self.members else "A book holds up to 30 people")
        names = [c.name for c in self.categories]
        if len(names) > 60:
            raise ValueError("A book holds up to 60 categories")
        if len(set(names)) < len(names):
            raise ValueError("Two categories have the same name")
        plain = {c.name for c in self.categories if not c.split}
        for category in self.categories:
            parts = category.split or {}
            if any(n not in plain or not p > 0 for n, p in parts.items()):
                raise ValueError(f"{category.name} splits into a missing category")
            if parts and not abs(sum(parts.values()) - 100) < 0.001:
                raise ValueError(f"{category.name} must add up to 100%")
        return self


class NewBook(BookChange):
    mode: Literal["trip", "daily"]
    settle_currency: Currency


cents = lambda value: math.floor(value * 100 + 0.5)


class Expense(BaseModel):
    name: words("Name", 120)
    amount: number("Enter an amount above zero", 0.01, 1e12)
    currency: Currency
    rate: float | None = None
    rate_source: str | None = None
    category: str | None = None
    paid_by: str
    payers: dict[str, number("Choose who paid, and how much", 0.01, 1e12)] | None = None
    shares: Shares | None
    reference: Annotated[str, BeforeValidator(lambda v: str(v or "").strip())] = ""
    local_time: Annotated[str, BeforeValidator(is_time)]
    local_tz: Zone

    @model_validator(mode="after")
    def check(self):
        self.category = (self.category or "").strip() or None
        if self.category and len(self.category) > 40:
            raise ValueError("Category must be 1 to 40 characters")
        if len(self.reference) > 200:
            raise ValueError("Reference must be 200 characters or less")
        if self.shares is not None:
            self.shares = {m: s for m, s in self.shares.items() if s}
            if not self.shares:
                raise ValueError("Choose who it was for")
        if self.payers is not None:
            if len(self.payers) < 2 or self.paid_by not in self.payers:
                raise ValueError("Choose who paid, and how much")
            if sum(map(cents, self.payers.values())) != cents(self.amount):
                raise ValueError(f"Payments must add up to {self.amount:.2f}")
        return self


class Payment(BaseModel):
    from_id: str
    to_id: str
    amount: number("Payment amount is invalid", 1, 2**53, whole=True)

    @model_validator(mode="before")
    @classmethod
    def names(cls, data):
        return {"from_id": data.get("from"), "to_id": data.get("to"), "amount": data.get("amount")} if isinstance(data, dict) else data

    @model_validator(mode="after")
    def check(self):
        if self.from_id == self.to_id:
            raise ValueError("Choose who paid whom")
        return self
