import os
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import yaml
from google.ads.googleads.client import GoogleAdsClient
from google.ads.googleads.errors import GoogleAdsException
from google.protobuf.json_format import MessageToDict
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("google-ads")

_client: GoogleAdsClient | None = None


def _get_client() -> GoogleAdsClient:
    global _client
    if _client is not None:
        return _client

    creds_path = os.environ.get("GOOGLE_ADS_CREDENTIALS")
    if not creds_path:
        raise ValueError(
            "GOOGLE_ADS_CREDENTIALS env var must point to a google-ads.yaml file"
        )

    with open(creds_path) as f:
        credentials = yaml.safe_load(f)

    login_customer_id = credentials.pop("login_customer_id", None)
    client = GoogleAdsClient.load_from_dict(credentials, version="v23")
    if login_customer_id:
        client.login_customer_id = str(login_customer_id)

    _client = client
    return _client


@mcp.tool()
def list_customers(
    customer_filter: str = "",
) -> str:
    """List accessible Google Ads customer accounts under the MCC.

    Args:
        customer_filter: Optional GAQL WHERE clause filter for customer_client
            (e.g. "LIKE '%Branding%'" to filter by name). Applied to
            customer_client.descriptive_name.
    """
    client = _get_client()
    service = client.get_service("GoogleAdsService")
    login_id = client.login_customer_id

    query = """
        SELECT
            customer_client.id,
            customer_client.descriptive_name,
            customer_client.status,
            customer_client.manager,
            customer_client.level
        FROM customer_client
        WHERE customer_client.level <= 2
          AND customer_client.manager = FALSE
          AND customer_client.hidden = FALSE
          AND customer_client.status = ENABLED
    """
    if customer_filter:
        query += f" AND customer_client.descriptive_name {customer_filter}"

    try:
        response = service.search(customer_id=str(login_id), query=query)
        results = []
        for row in response.results:
            cc = row.customer_client
            results.append(
                {"id": str(cc.id), "name": cc.descriptive_name, "status": cc.status.name}
            )
        return json.dumps(results, indent=2, ensure_ascii=False)
    except GoogleAdsException as ex:
        return _format_error(ex)


@mcp.tool()
def run_gaql_query(
    customer_id: str,
    query: str,
    page_size: int = 100,
) -> str:
    """Execute a GAQL (Google Ads Query Language) query against a customer account.

    Use list_customers first to find valid customer_id values.
    Use list_resource_fields to discover available fields for each resource.

    Args:
        customer_id: The Google Ads customer ID (digits only, no dashes).
        query: A valid GAQL query string.
        page_size: Max rows to return (default 100, max 10000).
    """
    client = _get_client()
    service = client.get_service("GoogleAdsService")
    page_size = min(page_size, 10000)

    try:
        stream = service.search_stream(customer_id=customer_id, query=query)
        rows = []
        for batch in stream:
            for row in batch.results:
                rows.append(MessageToDict(row._pb))
                if len(rows) >= page_size:
                    break
            if len(rows) >= page_size:
                break

        return json.dumps(
            {"row_count": len(rows), "rows": rows},
            indent=2,
            ensure_ascii=False,
        )
    except GoogleAdsException as ex:
        return _format_error(ex)


@mcp.tool()
def list_resource_fields(
    resource_name: str,
) -> str:
    """List available fields and segments for a Google Ads resource type.

    Useful for building GAQL queries. Returns field names, types, and
    whether they are selectable/filterable/sortable.

    Args:
        resource_name: The resource type (e.g. "campaign", "ad_group",
            "ad_group_ad", "customer_client", "keyword_view", "segments").
    """
    client = _get_client()
    service = client.get_service("GoogleAdsFieldService")
    query = f"""
        SELECT
            name,
            category,
            data_type,
            selectable,
            filterable,
            sortable,
            selectable_with,
            metrics
        WHERE name LIKE '{resource_name}.%'
           OR name LIKE '{resource_name}'
    """

    try:
        response = service.search_google_ads_fields(query=query)
        fields = []
        for field in response:
            fields.append(
                {
                    "name": field.name,
                    "category": field.category.name,
                    "data_type": field.data_type.name,
                    "selectable": field.selectable,
                    "filterable": field.filterable,
                    "sortable": field.sortable,
                }
            )
        fields.sort(key=lambda f: f["name"])
        return json.dumps(fields, indent=2, ensure_ascii=False)
    except GoogleAdsException as ex:
        return _format_error(ex)


_MUTABLE_STATUSES = {"ENABLED", "PAUSED"}


def _validation_error(message: str) -> str:
    return json.dumps(
        {"error": True, "details": [{"message": message, "field": None}]},
        indent=2,
        ensure_ascii=False,
    )


def _require_digits(value: str, field: str) -> str | None:
    if not str(value).isdigit():
        return f"{field} must contain digits only, with no dashes"
    return None


def _amount_to_micros(amount: float | int | str) -> int:
    try:
        decimal_amount = Decimal(str(amount))
    except InvalidOperation as exc:
        raise ValueError("amount must be a positive number in account currency") from exc
    if not decimal_amount.is_finite() or decimal_amount <= 0:
        raise ValueError("amount must be a positive number in account currency")
    return int(
        (decimal_amount * Decimal(1_000_000)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )


@mcp.tool()
def update_campaign_status(
    customer_id: str,
    campaign_id: str,
    status: str,
    validate_only: bool = False,
) -> str:
    """Pause or enable a campaign in a live Google Ads account.

    status must be ENABLED or PAUSED. REMOVED is rejected.
    Set validate_only to true to ask the API to check the change without applying it.

    Args:
        customer_id: Google Ads customer ID, digits only.
        campaign_id: Campaign ID, digits only.
        status: ENABLED or PAUSED.
        validate_only: When true, validate the mutate and do not apply it.
    """
    for field, value in (("customer_id", customer_id), ("campaign_id", campaign_id)):
        message = _require_digits(value, field)
        if message:
            return _validation_error(message)

    normalized_status = status.strip().upper()
    if normalized_status not in _MUTABLE_STATUSES:
        return _validation_error("status must be ENABLED or PAUSED")

    client = _get_client()
    service = client.get_service("CampaignService")
    operation = client.get_type("CampaignOperation")
    campaign = operation.update
    campaign.resource_name = service.campaign_path(customer_id, campaign_id)
    campaign.status = getattr(client.enums.CampaignStatusEnum, normalized_status)
    operation.update_mask.paths.append("status")

    try:
        response = service.mutate_campaigns(
            customer_id=customer_id,
            operations=[operation],
            validate_only=validate_only,
        )
    except GoogleAdsException as ex:
        return _format_error(ex)

    result = response.results[0] if response.results else None
    return json.dumps(
        {
            "error": False,
            "validate_only": validate_only,
            "resource_name": (
                result.resource_name if result else campaign.resource_name
            ),
            "customer_id": customer_id,
            "campaign_id": campaign_id,
            "status": normalized_status,
        },
        indent=2,
        ensure_ascii=False,
    )


@mcp.tool()
def update_campaign_budget(
    customer_id: str,
    campaign_id: str,
    amount: float,
    validate_only: bool = False,
) -> str:
    """Set the daily budget of a campaign, in the account currency.

    Looks up the campaign's budget and updates amount_micros. A shared budget
    is used by every campaign attached to it; the response sets
    explicitly_shared when that is the case. Only STANDARD daily budgets are
    updated. Set validate_only to true to check the change without applying it.

    Args:
        customer_id: Google Ads customer ID, digits only.
        campaign_id: Campaign ID, digits only.
        amount: New daily budget in account currency, for example 1500.00.
        validate_only: When true, validate the mutate and do not apply it.
    """
    for field, value in (("customer_id", customer_id), ("campaign_id", campaign_id)):
        message = _require_digits(value, field)
        if message:
            return _validation_error(message)

    try:
        amount_micros = _amount_to_micros(amount)
    except ValueError as exc:
        return _validation_error(str(exc))

    client = _get_client()
    google_ads = client.get_service("GoogleAdsService")
    query = f"""
        SELECT
            campaign.id,
            campaign.name,
            campaign_budget.id,
            campaign_budget.amount_micros,
            campaign_budget.explicitly_shared,
            campaign_budget.type
        FROM campaign
        WHERE campaign.id = {campaign_id}
    """

    try:
        response = google_ads.search(customer_id=customer_id, query=query)
        rows = list(response.results)
    except GoogleAdsException as ex:
        return _format_error(ex)

    if not rows:
        return _validation_error(f"campaign {campaign_id} was not found")

    budget = rows[0].campaign_budget
    if budget.type.name != "STANDARD":
        return _validation_error(
            f"campaign budget type is {budget.type.name}; only STANDARD daily budgets can be updated"
        )

    service = client.get_service("CampaignBudgetService")
    operation = client.get_type("CampaignBudgetOperation")
    campaign_budget = operation.update
    campaign_budget.resource_name = service.campaign_budget_path(customer_id, str(budget.id))
    campaign_budget.amount_micros = amount_micros
    operation.update_mask.paths.append("amount_micros")

    try:
        mutate_response = service.mutate_campaign_budgets(
            customer_id=customer_id,
            operations=[operation],
            validate_only=validate_only,
        )
    except GoogleAdsException as ex:
        return _format_error(ex)

    result = mutate_response.results[0] if mutate_response.results else None
    return json.dumps(
        {
            "error": False,
            "validate_only": validate_only,
            "resource_name": (
                result.resource_name if result else campaign_budget.resource_name
            ),
            "customer_id": customer_id,
            "campaign_id": campaign_id,
            "campaign_name": rows[0].campaign.name,
            "budget_id": str(budget.id),
            "explicitly_shared": bool(budget.explicitly_shared),
            "previous_amount_micros": int(budget.amount_micros),
            "amount_micros": amount_micros,
        },
        indent=2,
        ensure_ascii=False,
    )


def _format_error(ex: GoogleAdsException) -> str:
    errors = []
    for error in ex.failure.errors:
        errors.append(
            {
                "message": error.message,
                "field": (
                    error.location.field_path_elements[0].field_name
                    if error.location and error.location.field_path_elements
                    else None
                ),
            }
        )
    return json.dumps(
        {"error": True, "request_id": ex.request_id, "details": errors},
        indent=2,
        ensure_ascii=False,
    )


def main():
    mcp.run()


if __name__ == "__main__":
    main()
