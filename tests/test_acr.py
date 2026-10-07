from __future__ import annotations

import io
from datetime import date, datetime

import pytest
from openpyxl import Workbook

from app.acr import (
    STATUS_CURRENT,
    STATUS_DROPPING,
    STATUS_INCREASING,
    STATUS_NEW,
    STATUS_STABLE,
    ServiceTrend,
    analyze_acr_export,
    compute_trends,
    describe_trends,
    parse_month,
    services_for_update,
)
from app.errors import ACRError

AS_OF = date(2026, 10, 7)


def _long_csv(rows: list[tuple[str, str, str]], *, header: str = "") -> bytes:
    head = header or "TPID,Service Level 1,Service Level 2,Fiscal Month,ACR ($)"
    lines = [head] + [f"123,Compute,{svc},{month},\"{amount}\"" for svc, month, amount in rows]
    return "\n".join(lines).encode()


def _by_service(analysis) -> dict[str, ServiceTrend]:  # type: ignore[no-untyped-def]
    return {trend.service: trend for trend in analysis.services}


@pytest.mark.parametrize(
    "value,expected",
    [
        ("FY26-Mar", date(2026, 3, 1)),
        ("FY26-Jul", date(2025, 7, 1)),
        ("FY27 Sep", date(2026, 9, 1)),
        ("FY26-M09", date(2026, 3, 1)),
        ("FY26-P01", date(2025, 7, 1)),
        ("March 2026", date(2026, 3, 1)),
        ("Mar-26", date(2026, 3, 1)),
        ("2026-03", date(2026, 3, 1)),
        ("2026-03-15", date(2026, 3, 1)),
        ("202603", date(2026, 3, 1)),
        (20260301, date(2026, 3, 1)),
        ("03/2026", date(2026, 3, 1)),
        ("3/1/2026", date(2026, 3, 1)),
        ("25/03/2026", date(2026, 3, 1)),
        (datetime(2026, 3, 31, 12), date(2026, 3, 1)),
        ("Total", None),
        ("", None),
        ("FY26-M13", None),
    ],
)
def test_parse_month_handles_msxi_formats(value: object, expected: date | None) -> None:
    assert parse_month(value) == expected


def test_long_export_classifies_trends_from_complete_months_only() -> None:
    months = ["FY26-Apr", "FY26-May", "FY26-Jun", "FY27-Jul", "FY27-Aug", "FY27-Sep"]
    rows: list[tuple[str, str, str]] = []
    for month in months:
        rows.append(("Azure App Service", month, "1,000.00"))
        rows.append(("Virtual Machines", month, "10000"))
        rows.append(("Storage", month, "500"))
    for month in months[3:]:
        rows.append(("Azure App Service", month, "1,000.00"))  # doubles recent months
        rows.append(("Azure OpenAI", month, "300"))
    for month in months[:3]:
        rows.append(("Storage", month, "500"))  # prior months twice as high
    rows.append(("Virtual Machines", "FY27-Oct", "99999"))  # current month: excluded
    rows.append(("Grand Total", "FY27-Sep", "1"))
    rows.append(("Virtual Machines", "not a month", "5"))

    analysis = analyze_acr_export(_long_csv(rows), "acr.csv", as_of=AS_OF)
    trends = _by_service(analysis)

    assert analysis.service_column == "Service Level 2"
    assert analysis.period_label == "Jul\u2013Sep 2026 vs Apr\u2013Jun 2026"
    assert trends["Azure App Service"].status == STATUS_INCREASING
    assert trends["Azure OpenAI"].status == STATUS_NEW
    assert trends["Azure OpenAI"].change_pct is None
    assert trends["Storage"].status == STATUS_DROPPING
    assert trends["Virtual Machines"].status == STATUS_STABLE
    assert trends["Virtual Machines"].latest_month_acr == 10000
    assert any("Oct 2026" in note for note in analysis.excluded)
    assert any("total" in note for note in analysis.excluded)
    assert any("recognizable month" in note for note in analysis.excluded)


def test_day_normalization_keeps_equal_daily_usage_stable() -> None:
    # Same daily rate (100/day): raw totals differ only because months have different lengths.
    amounts = {
        "Svc": {
            date(2026, 1, 1): 3100.0, date(2026, 2, 1): 2800.0, date(2026, 3, 1): 3100.0,
            date(2026, 4, 1): 3000.0, date(2026, 5, 1): 3100.0, date(2026, 6, 1): 3000.0,
        },
        "Feb only": {date(2026, 2, 1): 2800.0, date(2026, 5, 1): 3100.0},
    }

    analysis = compute_trends("Service", amounts, as_of=date(2026, 7, 15))
    trends = _by_service(analysis)

    assert trends["Svc"].status == STATUS_STABLE
    assert abs(trends["Svc"].change_pct or 0) < 1


def test_materiality_ignores_small_absolute_swings() -> None:
    amounts = {
        "Tiny": {date(2026, m, 1): (10.0 if m <= 3 else 40.0) for m in range(1, 7)},
    }

    trends = _by_service(compute_trends("Service", amounts, as_of=date(2026, 7, 1)))

    assert trends["Tiny"].status == STATUS_STABLE
    assert (trends["Tiny"].change_pct or 0) > 100


def test_short_history_uses_smaller_window_and_warns() -> None:
    amounts = {"Svc": {date(2026, 8, 1): 1000.0, date(2026, 9, 1): 2000.0}}

    analysis = compute_trends("Service", amounts, as_of=AS_OF)

    assert analysis.recent_months == [date(2026, 9, 1)]
    assert analysis.prior_months == [date(2026, 8, 1)]
    assert analysis.services[0].status == STATUS_INCREASING
    assert any("2 consecutive complete month" in w for w in analysis.warnings)

    single = compute_trends("Service", {"Svc": {date(2026, 9, 1): 5.0}}, as_of=AS_OF)
    assert single.services[0].status == STATUS_CURRENT


def test_gap_in_months_uses_latest_consecutive_run() -> None:
    amounts = {
        "Svc": {date(2026, 1, 1): 1.0, date(2026, 7, 1): 100.0,
                date(2026, 8, 1): 100.0, date(2026, 9, 1): 100.0},
    }

    analysis = compute_trends("Service", amounts, as_of=AS_OF)

    assert date(2026, 1, 1) not in analysis.recent_months + analysis.prior_months
    assert any("gap" in w for w in analysis.warnings)


def test_wide_excel_export_with_title_rows_and_month_columns() -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["MSXi Azure Consumption export"])
    sheet.append([])
    sheet.append(["Service Name", datetime(2026, 7, 1), "Aug-26", "2026-09", "FY27 Total"])
    sheet.append(["Azure Kubernetes Service", 1000, 1500, "$2,000.00", 4500])
    sheet.append(["Azure Monitor", 300, None, 300, 600])
    buf = io.BytesIO()
    workbook.save(buf)

    analysis = analyze_acr_export(buf.getvalue(), "acr.xlsx", as_of=AS_OF)
    trends = _by_service(analysis)

    assert analysis.service_column == "Service Name"
    assert analysis.recent_months == [date(2026, 9, 1)]
    assert trends["Azure Kubernetes Service"].status == STATUS_INCREASING
    assert trends["Azure Monitor"].latest_month_acr == 300


def test_multiple_customers_warn() -> None:
    content = (
        b"TPID,Service Name,Month,ACR\n"
        b"1,Storage,2026-08,100\n2,Storage,2026-08,100\n1,Storage,2026-09,100\n"
    )

    analysis = analyze_acr_export(content, "acr.csv", as_of=AS_OF)

    assert any("2 customers" in w for w in analysis.warnings)


@pytest.mark.parametrize(
    "content,filename,message",
    [
        (b"Foo,Bar\n1,2\n", "acr.csv", "could not find the ACR columns"),
        (b"Service Name,Month,ACR\nStorage,2026-10,100\n", "acr.csv", "no complete months"),
        (b"Service Name,Month,ACR\nStorage,2026-09,abc\n", "acr.csv", "no service rows"),
        (b"anything", "acr.pdf", ".csv or .xlsx"),
        (b"not a workbook", "acr.xlsx", "could not open the Excel file"),
    ],
)
def test_invalid_exports_raise_clear_errors(content: bytes, filename: str, message: str) -> None:
    with pytest.raises(ACRError, match=message):
        analyze_acr_export(content, filename, as_of=AS_OF)


def _trend(service: str, status: str = STATUS_INCREASING, pct: float | None = 24.0) -> ServiceTrend:
    return ServiceTrend(service, status, pct, 1000.0, 800.0, 1000.0)


def test_services_match_update_titles_by_name_or_acronym() -> None:
    services = [
        _trend("Azure App Service"),
        _trend("Azure Kubernetes Service"),
        _trend("Virtual Machines"),
        _trend("Azure Database for PostgreSQL"),
        _trend("Other"),
        _trend("Storage"),
    ]

    def names(title: str) -> list[str]:
        return [t.service for t in services_for_update(title, services)]

    assert names("Generally Available: Azure App Service - New Premium v4 Offering") == [
        "Azure App Service"
    ]
    assert names("Generally Available: Ubuntu 24.04 support in AKS") == [
        "Azure Kubernetes Service"
    ]
    assert names("Generally Available: AMD Turin Dasv7-series Virtual Machines") == [
        "Virtual Machines"
    ]
    assert names(
        "Generally Available: Latest minor versions in Azure Database for PostgreSQL"
    ) == ["Azure Database for PostgreSQL"]
    assert names("Public Preview: Smart Tier (Azure Blob Storage and ADLS)") == ["Storage"]
    assert names("Generally Available: Azure Container Apps serverless GPUs") == []
    assert names("Other changes this month") == []


def test_trend_description_never_contains_amounts() -> None:
    text = describe_trends(
        [_trend("Azure App Service"), _trend("Azure OpenAI", STATUS_NEW, None),
         _trend("Storage", STATUS_DROPPING, -32.4)],
        "Jul\u2013Sep 2026 vs Apr\u2013Jun 2026",
    )

    assert "Azure App Service consumption is increasing (+24%)" in text
    assert "Azure OpenAI consumption is newly adopted" in text
    assert "Storage consumption is decreasing (-32%)" in text
    assert "Jul\u2013Sep 2026 vs Apr\u2013Jun 2026" in text
    assert "1000" not in text and "$" not in text
    assert describe_trends([]) == ""
