"""Customer Azure consumption (ACR) trends from an exported MSXi report.

The CSA exports the customer's Azure Consumed Revenue by service and month (CSV or Excel,
long or wide layout). This module:

* reads the export without assuming a fixed schema (service, month, and ACR columns are
  detected from common MSXi / FinHub / C360 header names, or months may be columns);
* keeps only complete calendar months (the current or any future month is excluded);
* compares the day-normalized average of the latest complete months with the same number of
  preceding months, so 28- and 31-day months are comparable;
* classifies each service as increasing, new, stable, dropping, or current (not enough
  history); and
* matches services to TUB update titles by their names, without any topic-specific rules.

Customer ACR is confidential financial data: it is never persisted or logged here, and only
trend direction and rounded percentages are intended for generated content.
"""

from __future__ import annotations

import calendar
import csv
import io
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

from .errors import ACRError

TREND_THRESHOLD = 0.10  # +/-10% change in day-normalized ACR
MATERIAL_MONTHLY_CHANGE = 100.0  # ignore movements smaller than this (currency/month)
MAX_WINDOW_MONTHS = 3
AVERAGE_MONTH_DAYS = 30.44  # presentation only; comparisons use daily rates

STATUS_INCREASING = "increasing"
STATUS_NEW = "new"
STATUS_STABLE = "stable"
STATUS_DROPPING = "dropping"
STATUS_CURRENT = "current"  # in use, but too little history for a trend

_HEADER_SCAN_ROWS = 30
_MONTH_NAMES = {
    name.casefold(): index
    for index in range(1, 13)
    for name in (calendar.month_name[index], calendar.month_abbr[index])
}
_MONTH_NAMES["sept"] = 9

# Most granular *named* service level first: SL2 / service names read like TUB titles.
_SERVICE_HEADER_PATTERNS = (
    r"servicelevel2(name)?",
    r"sl2(name)?",
    r"azureservicename",
    r"servicename",
    r"azureservice",
    r"service",
    r"metercategory",
    r"servicelevel3(name)?",
    r"sl3(name)?",
    r"servicelevel1(name)?",
    r"sl1(name)?",
    r"servicelevel4(name)?",
    r"sl4(name)?",
    r"productname",
    r"product",
)
_MONTH_HEADER_PATTERNS = (
    r"(calendar|fiscal|billing|usage|consumption)?month(name|year|key|id)?",
    r"monthyear",
    r"yearmonth",
    r"(calendar)?date",
    r"period",
)
_AMOUNT_HEADER_PATTERNS = (
    r"\$?acr(usd|\$|amount|actual|value)?",
    r"(total|monthly)acr",
    r"azureconsumedrevenue(usd|actual)?",
    r"consumedrevenue",
    r"acrafter(credits)?",
    r"revenue",
    r"amount",
)
_CUSTOMER_HEADERS = ("tpid", "toptpid", "customer", "customername", "accountname",
                     "topparentname", "topparent")
_TOTAL_ROW = re.compile(r"^(grand\s*)?(sub)?totals?\b", re.IGNORECASE)
_NUMBER_CLEAN = re.compile(r"[,$€£\s]")


@dataclass(frozen=True)
class ServiceTrend:
    service: str
    status: str
    change_pct: float | None  # day-normalized change; None when there is no prior usage
    recent_monthly: float  # day-normalized monthly average of the recent window
    prior_monthly: float | None
    latest_month_acr: float


@dataclass
class ACRAnalysis:
    service_column: str
    recent_months: list[date]
    prior_months: list[date]
    services: list[ServiceTrend]
    excluded: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def period_label(self) -> str:
        if not self.recent_months:
            return ""
        recent = _range_label(self.recent_months)
        if not self.prior_months:
            return recent
        return f"{recent} vs {_range_label(self.prior_months)}"


# ---------- reading ----------

def _normalize_header(value: object) -> str:
    return re.sub(r"[^a-z0-9$]", "", str(value or "").casefold())


def _read_rows(content: bytes, filename: str) -> list[list[list[object]]]:
    """Return candidate tables (one per worksheet) as lists of rows."""
    suffix = filename.rsplit(".", 1)[-1].casefold() if "." in filename else ""
    if suffix in {"xlsx", "xlsm"}:
        from openpyxl import load_workbook

        try:
            workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception as exc:  # openpyxl raises several unrelated types
            raise ACRError(f"could not open the Excel file: {type(exc).__name__}") from exc
        try:
            return [
                [list(row) for row in sheet.iter_rows(values_only=True)]
                for sheet in workbook.worksheets
            ]
        finally:
            workbook.close()
    if suffix in {"csv", "txt"}:
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("cp1252", errors="replace")
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
            delimiter = dialect.delimiter
        except csv.Error:
            delimiter = ","
        return [[list(row) for row in csv.reader(io.StringIO(text), delimiter=delimiter)]]
    raise ACRError("the ACR export must be a .csv or .xlsx file")


def _match_header(headers: Sequence[str], patterns: Sequence[str]) -> int | None:
    for pattern in patterns:
        regex = re.compile(rf"^{pattern}$")
        for index, header in enumerate(headers):
            if header and regex.match(header):
                return index
    return None


def parse_month(value: object) -> date | None:
    """Parse common MSXi/FinHub/C360 month labels to the first day of a calendar month."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return date(value.year, value.month, 1)
    if isinstance(value, date):
        return date(value.year, value.month, 1)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        digits = str(int(value)) if float(value).is_integer() else ""
        return _from_digits(digits)
    text = str(value).strip()
    if not text:
        return None
    match = re.fullmatch(r"FY\s?'?(\d{2}|\d{4})[\s\-_/]*([A-Za-z]{3,9})", text, re.IGNORECASE)
    if match:
        month = _MONTH_NAMES.get(match.group(2).casefold())
        return _fiscal(match.group(1), month) if month else None
    match = re.fullmatch(r"FY\s?'?(\d{2}|\d{4})[\s\-_/]*[MP](\d{1,2})", text, re.IGNORECASE)
    if match:
        period = int(match.group(2))
        if not 1 <= period <= 12:
            return None
        return _fiscal(match.group(1), (period + 5) % 12 + 1)
    match = re.fullmatch(r"(\d{4})[-/.](\d{1,2})(?:[-/.]\d{1,2})?(?:[ T].*)?", text)
    if match:
        return _valid(int(match.group(1)), int(match.group(2)))
    if re.fullmatch(r"\d{6}|\d{8}", text):
        return _from_digits(text)
    match = re.fullmatch(r"(\d{1,2})[-/.](\d{4})", text)
    if match:
        return _valid(int(match.group(2)), int(match.group(1)))
    match = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})(?:[ T].*)?", text)
    if match:
        first, second, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
        return _valid(year, second if first > 12 else first)
    match = re.fullmatch(r"([A-Za-z]{3,9})\.?[\s\-_/',]*(\d{2}|\d{4})", text)
    if match:
        month = _MONTH_NAMES.get(match.group(1).casefold())
        year = int(match.group(2))
        return _valid(year + 2000 if year < 100 else year, month) if month else None
    match = re.fullmatch(r"(\d{4})[\s\-_/]*([A-Za-z]{3,9})", text)
    if match:
        month = _MONTH_NAMES.get(match.group(2).casefold())
        return _valid(int(match.group(1)), month) if month else None
    return None


def _from_digits(digits: str) -> date | None:
    if len(digits) in (6, 8):
        return _valid(int(digits[:4]), int(digits[4:6]))
    return None


def _fiscal(year_text: str, month: int) -> date | None:
    """Microsoft fiscal years start in July: FY26-Mar is March 2026, FY26-Jul is July 2025."""
    fiscal_year = int(year_text)
    fiscal_year += 2000 if fiscal_year < 100 else 0
    return _valid(fiscal_year - 1 if month >= 7 else fiscal_year, month)


def _valid(year: int, month: int | None) -> date | None:
    if month is None or not 1 <= month <= 12 or not 2000 <= year <= 2100:
        return None
    return date(year, month, 1)


def _parse_amount(value: object) -> float | None:
    """Return a number, or None when the cell is blank or not numeric (never assumed zero)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text or text in {"-", "—", "N/A", "n/a"}:
        return None
    negative = text.startswith("(") and text.endswith(")")
    text = _NUMBER_CLEAN.sub("", text.strip("()"))
    try:
        number = float(text)
    except ValueError:
        return None
    return -number if negative else number


@dataclass
class _Table:
    service_index: int
    service_column: str
    month_index: int | None
    amount_index: int | None
    month_columns: dict[int, date]
    customer_index: int | None
    header_row: int


def _detect_table(rows: list[list[object]]) -> _Table | None:
    for row_index, row in enumerate(rows[:_HEADER_SCAN_ROWS]):
        headers = [_normalize_header(cell) for cell in row]
        service_index = _match_header(headers, _SERVICE_HEADER_PATTERNS)
        if service_index is None:
            continue
        month_columns = {
            index: month
            for index, cell in enumerate(row)
            if index != service_index and (month := parse_month(cell)) is not None
        }
        month_index = _match_header(headers, _MONTH_HEADER_PATTERNS)
        amount_index = _match_header(headers, _AMOUNT_HEADER_PATTERNS)
        long_format = month_index is not None and amount_index is not None
        if not long_format and len(month_columns) < 2:
            continue
        customer_index = next(
            (i for i, h in enumerate(headers) if h in _CUSTOMER_HEADERS), None
        )
        return _Table(
            service_index=service_index,
            service_column=str(row[service_index]).strip(),
            month_index=month_index if long_format else None,
            amount_index=amount_index if long_format else None,
            month_columns={} if long_format else month_columns,
            customer_index=customer_index,
            header_row=row_index,
        )
    return None


def read_acr_export(
    content: bytes, filename: str
) -> tuple[str, dict[str, dict[date, float]], list[str], list[str]]:
    """Return (service_column, service -> month -> ACR, excluded notes, warnings)."""
    for rows in _read_rows(content, filename):
        table = _detect_table(rows)
        if table is not None:
            break
    else:
        raise ACRError(
            "could not find the ACR columns. The export needs a service column (for example "
            "'Service Level 2' or 'Service Name') and either 'Month' + 'ACR' columns or one "
            "column per month."
        )

    amounts: dict[str, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    customers: set[str] = set()
    total_rows = 0
    unparsed = 0
    for row in rows[table.header_row + 1:]:
        if not row or table.service_index >= len(row):
            continue
        service = str(row[table.service_index] or "").strip()
        if not service:
            continue
        if _TOTAL_ROW.match(service):
            total_rows += 1
            continue
        if table.customer_index is not None and table.customer_index < len(row):
            customer = str(row[table.customer_index] or "").strip()
            if customer:
                customers.add(customer)
        if table.month_index is not None and table.amount_index is not None:
            month = parse_month(row[table.month_index]) if table.month_index < len(row) else None
            amount = (
                _parse_amount(row[table.amount_index])
                if table.amount_index < len(row)
                else None
            )
            if month is None or amount is None:
                unparsed += 1
                continue
            amounts[service][month] += amount
        else:
            for index, month in table.month_columns.items():
                amount = _parse_amount(row[index]) if index < len(row) else None
                if amount is not None:
                    amounts[service][month] += amount

    if not amounts:
        raise ACRError("the ACR export contains no service rows with numeric monthly values")
    excluded: list[str] = []
    if total_rows:
        excluded.append(f"{total_rows} total/subtotal row(s)")
    if unparsed:
        excluded.append(f"{unparsed} row(s) without a recognizable month or numeric ACR")
    warnings: list[str] = []
    if len(customers) > 1:
        warnings.append(
            f"The export contains {len(customers)} customers/TPIDs; their ACR is combined. "
            "Export a single customer for customer-specific trends."
        )
    return (
        table.service_column,
        {service: dict(months) for service, months in amounts.items()},
        excluded,
        warnings,
    )


# ---------- trends ----------

def _days(month: date) -> int:
    return calendar.monthrange(month.year, month.month)[1]


def _shift(month: date, offset: int) -> date:
    index = month.year * 12 + month.month - 1 + offset
    return date(index // 12, index % 12 + 1, 1)


def _range_label(months: Sequence[date]) -> str:
    first, last = min(months), max(months)
    if first == last:
        return first.strftime("%b %Y")
    if first.year == last.year:
        return f"{first.strftime('%b')}\u2013{last.strftime('%b %Y')}"
    return f"{first.strftime('%b %Y')}\u2013{last.strftime('%b %Y')}"


def _daily_rate(months: Iterable[date], amounts: dict[date, float]) -> float:
    months = list(months)
    days = sum(_days(month) for month in months)
    return sum(amounts.get(month, 0.0) for month in months) / days if days else 0.0


def compute_trends(
    service_column: str,
    amounts: dict[str, dict[date, float]],
    *,
    as_of: date | None = None,
    excluded: list[str] | None = None,
    warnings: list[str] | None = None,
) -> ACRAnalysis:
    """Classify each service from complete months only, using day-normalized ACR."""
    as_of = as_of or date.today()
    current_month = date(as_of.year, as_of.month, 1)
    excluded = list(excluded or [])
    warnings = list(warnings or [])
    all_months = sorted({month for months in amounts.values() for month in months})
    incomplete = [month for month in all_months if month >= current_month]
    if incomplete:
        excluded.append(
            "incomplete or future month(s): " + ", ".join(m.strftime("%b %Y") for m in incomplete)
        )
    covered = [month for month in all_months if month < current_month]
    if not covered:
        raise ACRError("the ACR export has no complete months (the current month is excluded)")

    # Use the most recent run of consecutive complete months; a gap means unavailable data.
    run = [covered[-1]]
    while _shift(run[0], -1) in covered:
        run.insert(0, _shift(run[0], -1))
    if len(run) < len(covered):
        warnings.append(
            "Months before a gap in the export were not used: "
            + ", ".join(m.strftime("%b %Y") for m in covered if m < run[0])
        )
    window = min(MAX_WINDOW_MONTHS, len(run) // 2)
    recent = run[-window:] if window else run[-1:]
    prior = run[-2 * window:-window] if window else []
    if window < MAX_WINDOW_MONTHS:
        warnings.append(
            f"Only {len(run)} consecutive complete month(s) available; "
            + (
                f"trends compare {window} month(s) with the {window} before."
                if window
                else "services are shown as current usage without a trend."
            )
        )

    latest = run[-1]
    services: list[ServiceTrend] = []
    for service, months in amounts.items():
        recent_daily = _daily_rate(recent, months)
        prior_daily = _daily_rate(prior, months) if prior else None
        if recent_daily <= 0 and (prior_daily is None or prior_daily <= 0):
            continue  # no positive ACR in the analyzed period
        change: float | None = None
        if prior_daily is None:
            status = STATUS_CURRENT
        elif prior_daily <= 0:
            status = STATUS_NEW
        else:
            change = (recent_daily - prior_daily) / prior_daily
            material = (
                abs(recent_daily - prior_daily) * AVERAGE_MONTH_DAYS >= MATERIAL_MONTHLY_CHANGE
            )
            if change > TREND_THRESHOLD and material:
                status = STATUS_INCREASING
            elif change < -TREND_THRESHOLD and material:
                status = STATUS_DROPPING
            else:
                status = STATUS_STABLE
        services.append(
            ServiceTrend(
                service=service,
                status=status,
                change_pct=None if change is None else round(change * 100, 1),
                recent_monthly=round(recent_daily * AVERAGE_MONTH_DAYS, 2),
                prior_monthly=(
                    None if prior_daily is None else round(prior_daily * AVERAGE_MONTH_DAYS, 2)
                ),
                latest_month_acr=round(months.get(latest, 0.0), 2),
            )
        )
    services.sort(key=lambda trend: (-trend.recent_monthly, trend.service.casefold()))
    return ACRAnalysis(
        service_column=service_column,
        recent_months=list(recent),
        prior_months=list(prior),
        services=services,
        excluded=excluded,
        warnings=warnings,
    )


def analyze_acr_export(content: bytes, filename: str, *, as_of: date | None = None) -> ACRAnalysis:
    service_column, amounts, excluded, warnings = read_acr_export(content, filename)
    return compute_trends(
        service_column, amounts, as_of=as_of, excluded=excluded, warnings=warnings
    )


# ---------- matching services to TUB updates ----------

_NAME_STOPWORDS = {"azure", "microsoft", "for", "and", "the", "of", "on", "in", "with", "by"}
_UNMATCHABLE = {"other", "others", "unassigned", "unknown", "misc", "miscellaneous", "na"}


def _stem(token: str) -> str:
    if len(token) >= 3 and token.endswith("s") and not token.endswith("ss"):
        token = token[:-1]
    return token[:6] if len(token) >= 7 else token


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.casefold())


def _service_terms(service: str) -> set[str]:
    terms = {_stem(t) for t in _tokens(service) if t not in _NAME_STOPWORDS}
    return set() if not terms or terms <= _UNMATCHABLE else terms


def _acronym(service: str) -> str | None:
    words = [w for w in re.findall(r"[A-Za-z]+", service) if w.casefold() not in
             {"for", "and", "the", "of", "on", "in", "with", "by"}]
    acronym = "".join(word[0] for word in words).casefold()
    return acronym if len(words) >= 2 and 2 <= len(acronym) <= 5 else None


def services_for_update(update_title: str, services: Iterable[ServiceTrend]) -> list[ServiceTrend]:
    """Services whose name (all significant words, or its acronym) appears in the title."""
    title_tokens = _tokens(update_title)
    title_terms = {_stem(t) for t in title_tokens}
    title_raw = set(title_tokens)
    matches: list[ServiceTrend] = []
    for trend in services:
        terms = _service_terms(trend.service)
        acronym = _acronym(trend.service)
        if (terms and terms <= title_terms) or (acronym and acronym in title_raw):
            matches.append(trend)
    return matches


_STATUS_PHRASES = {
    STATUS_INCREASING: "increasing",
    STATUS_NEW: "newly adopted (no usage in the prior period)",
    STATUS_STABLE: "stable",
    STATUS_DROPPING: "decreasing",
    STATUS_CURRENT: "in use (not enough history for a trend)",
}


def describe_trends(trends: Iterable[ServiceTrend], period: str = "") -> str:
    """Prompt-safe summary: trend direction and rounded percentage only, never amounts."""
    parts: list[str] = []
    for trend in trends:
        phrase = _STATUS_PHRASES.get(trend.status, trend.status)
        if trend.change_pct is not None and trend.status in (
            STATUS_INCREASING, STATUS_STABLE, STATUS_DROPPING
        ):
            phrase += f" ({trend.change_pct:+.0f}%)"
        parts.append(f"{trend.service} consumption is {phrase}")
    if not parts:
        return ""
    suffix = f" (day-normalized ACR, {period})" if period else " (day-normalized ACR)"
    return "; ".join(parts) + suffix + "."
