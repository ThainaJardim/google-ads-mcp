import os
import json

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
