"""Shapes of the data that comes in, and the checks every draft must pass."""
import json
import re
import unicodedata
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal

from pydantic import (BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints, ValidationError,
                      field_validator, model_validator)

BRIEF_LIMIT = 4000


def text(limit):
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=limit)]


Count = Annotated[StrictInt, Field(ge=0)]
Money = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,15}\.[0-9]{2}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Summary(Strict):
    """summary_v1, as exported by CampaignLens."""
    schema_version: Literal[1]
    snapshot_id: text(64)
    simulated: StrictBool
    period_start: date
    period_end: date
    campaign_id: text(40)
    currency: Literal["INR"]
    impressions: Count
    clicks: Count
    conversions: Count
    spend_inr: Money
    revenue_inr: Money

    @model_validator(mode="after")
    def consistent(self):
        if self.period_start > self.period_end:
            raise ValueError("the period ends before it starts")
        if not self.impressions >= self.clicks >= self.conversions:
            raise ValueError("expected impressions >= clicks >= conversions")
        if not self.simulated:
            raise ValueError("only simulated summaries are accepted")
        return self


class Brief(Strict):
    campaign_id: text(40)
    objective: text(300)
    audience_description: text(500)
    channel: Literal["instagram", "email"]
    tone: Literal["friendly", "professional", "playful"]
    approved_facts: Annotated[list[text(300)], Field(min_length=1, max_length=10)]
    prohibited_terms: Annotated[list[text(60)], Field(max_length=30)] = []
    cta: text(120)
    summary: Summary | None = None

    @field_validator("audience_description")
    @classmethod
    def describes_a_group(cls, value):
        if re.search(r"\S+@\S+\.\S+|(?<!\w)@\w+|\+?\d[\d\s-]{7,}\d", value):
            raise ValueError("describe a group, not individual people or contact details")
        return value

    @model_validator(mode="after")
    def fits_together(self):
        if self.summary and self.summary.campaign_id != self.campaign_id:
            raise ValueError("the performance summary is for a different campaign")
        if len(self.model_dump_json(exclude={"summary"})) > BRIEF_LIMIT:
            raise ValueError(f"the brief is longer than {BRIEF_LIMIT} characters")
        return self

    @property
    def facts(self):
        return {f"F{n}": fact for n, fact in enumerate(self.approved_facts, 1)}


class Copy(Strict):
    """What a provider, or an editor, may supply. Nothing else is accepted."""
    subject: Annotated[str, StringConstraints(max_length=80)]
    body: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    fact_ids: Annotated[list[text(4)], Field(max_length=10)]


def problems_from(error: ValidationError):
    return [f"{'.'.join(map(str, e['loc'])) or 'input'}: {e['msg'].removeprefix('Value error, ')}"
            for e in error.errors()]


def _plain(value):
    """Fold case, width and hidden characters so look-alike spellings compare equal."""
    folded = unicodedata.normalize("NFKC", value).casefold()
    return "".join(c for c in folded if unicodedata.category(c) != "Cf")


UNITS = {"%": "%", "percent": "%", "per cent": "%", "x": "x", "×": "x", "times": "x"}
NUMBER = re.compile(r"(₹|rs\.?|inr|\$|€|£)?\s*(\d[\d,]*(?:\.\d+)?)\s*(%|percent|per cent|x\b|×|times\b)?")
# "one" is left out because it is mostly a pronoun; the reviewer still reads the sentence.
CLAIM_WORDS = re.compile(
    r"\b(two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|fifty|sixty|seventy"
    r"|eighty|ninety|hundred|thousand|lakh|crore|million|half|double|triple|twice|free|guaranteed?)\b")


def _claims(value):
    value = _plain(value)
    numbers = {("" if not cur else "inr" if cur in ("₹", "rs", "rs.", "inr") else cur,
                Decimal(number.replace(",", "")), UNITS.get(unit, ""))
               for cur, number, unit in NUMBER.findall(value)}
    return numbers | set(CLAIM_WORDS.findall(value))


def _readable(claim):
    return claim if isinstance(claim, str) else "".join(map(str, claim))


def check_copy(brief, copy):
    """Return every reason this copy cannot go to review. Meaning is left to the reviewer."""
    problems = []
    if brief.channel == "instagram" and copy.subject:
        problems.append("Instagram copy has no subject.")
    if brief.channel == "email" and not copy.subject.strip():
        problems.append("Email copy needs a subject.")
    if not copy.subject.isprintable():
        problems.append("The subject must be one line.")
    if not copy.body.strip():
        problems.append("The body is empty.")
    unknown = [i for i in copy.fact_ids if i not in brief.facts]
    if unknown:
        problems.append(f"Unknown facts: {', '.join(unknown)}.")
    if not copy.fact_ids or len(set(copy.fact_ids)) != len(copy.fact_ids):
        problems.append("List each fact used, once.")
    words = f"{copy.subject}\n{copy.body}"
    for term in brief.prohibited_terms:
        if re.search(rf"(?<!\w){re.escape(_plain(term))}(?!\w)", _plain(words)):
            problems.append(f"Prohibited term: {term}.")
    support = " \n ".join([brief.cta, *(brief.facts[i] for i in copy.fact_ids if i in brief.facts)])
    for claim in sorted(map(_readable, _claims(words) - _claims(support))):
        problems.append(f"“{claim}” is not in the facts used.")
    return problems


def performance_note(brief):
    """Written by code, never by a provider. Empty without a summary."""
    if not brief.summary:
        return ""
    s = brief.summary
    spend, revenue = Decimal(s.spend_inr), Decimal(s.revenue_inr)

    def ratio(top, bottom, pattern, scale=1):
        if not bottom:
            return "unavailable"
        return pattern.format((scale * Decimal(top) / Decimal(bottom)).quantize(Decimal("0.01"), ROUND_HALF_UP))

    return (f"Simulated results for {s.campaign_id}, {s.period_start} to {s.period_end}: "
            f"CTR {ratio(s.clicks, s.impressions, '{}%', 100)}, CVR {ratio(s.conversions, s.clicks, '{}%', 100)}, "
            f"CPC {ratio(spend, s.clicks, '₹{}')}, CPA {ratio(spend, s.conversions, '₹{}')}, "
            f"ROAS {ratio(revenue, spend, '{}×')}. Source: {s.snapshot_id}.")


def parse_copy(raw):
    """Turn a provider's reply into Copy, or raise ValueError."""
    try:
        return Copy.model_validate(json.loads(raw))
    except ValidationError as exc:
        raise ValueError("; ".join(problems_from(exc))) from None
