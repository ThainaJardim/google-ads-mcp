import json
from types import SimpleNamespace

import pytest

from google_ads_mcp import server


class _Mask:
    def __init__(self):
        self.paths = []


class _Update:
    def __init__(self):
        self.resource_name = None
        self.status = None
        self.amount_micros = None


class _Operation:
    def __init__(self):
        self.update = _Update()
        self.update_mask = _Mask()


class _CampaignService:
    def __init__(self):
        self.calls = []

    def campaign_path(self, customer_id, campaign_id):
        return f"customers/{customer_id}/campaigns/{campaign_id}"

    def mutate_campaigns(self, customer_id, operations, validate_only=False):
        self.calls.append(
            {
                "customer_id": customer_id,
                "operations": operations,
                "validate_only": validate_only,
            }
        )
        return SimpleNamespace(
            results=[SimpleNamespace(resource_name=operations[0].update.resource_name)]
        )


class _BudgetService:
    def __init__(self):
        self.calls = []

    def campaign_budget_path(self, customer_id, budget_id):
        return f"customers/{customer_id}/campaignBudgets/{budget_id}"

    def mutate_campaign_budgets(self, customer_id, operations, validate_only=False):
        self.calls.append(
            {
                "customer_id": customer_id,
                "operations": operations,
                "validate_only": validate_only,
            }
        )
        return SimpleNamespace(
            results=[SimpleNamespace(resource_name=operations[0].update.resource_name)]
        )


class _AdsService:
    def __init__(self, row):
        self.row = row
        self.queries = []

    def search(self, customer_id, query):
        self.queries.append((customer_id, query))
        return SimpleNamespace(results=[self.row] if self.row is not None else [])


class _Client:
    def __init__(self, row=None):
        self.ads = _AdsService(row)
        self.campaigns = _CampaignService()
        self.budgets = _BudgetService()
        self.enums = SimpleNamespace(
            CampaignStatusEnum=SimpleNamespace(ENABLED="ENABLED", PAUSED="PAUSED")
        )
        self.types = []

    def get_service(self, name):
        return {
            "GoogleAdsService": self.ads,
            "CampaignService": self.campaigns,
            "CampaignBudgetService": self.budgets,
        }[name]

    def get_type(self, name):
        operation = _Operation()
        self.types.append((name, operation))
        return operation


def _budget_row(shared=False, budget_type="STANDARD"):
    return SimpleNamespace(
        campaign=SimpleNamespace(id=99, name="PMax RMSP"),
        campaign_budget=SimpleNamespace(
            id=7,
            amount_micros=1_500_000_000,
            explicitly_shared=shared,
            type=SimpleNamespace(name=budget_type),
        ),
    )


@pytest.fixture
def client(monkeypatch):
    fake = _Client(_budget_row(shared=True))
    monkeypatch.setattr(server, "_get_client", lambda: fake)
    return fake


def test_status_rejects_removed_without_calling_the_api(monkeypatch):
    called = False

    def fail():
        nonlocal called
        called = True
        raise AssertionError("client should not be created")

    monkeypatch.setattr(server, "_get_client", fail)
    payload = json.loads(server.update_campaign_status("123", "456", "REMOVED"))

    assert called is False
    assert payload["error"] is True
    assert "ENABLED or PAUSED" in payload["details"][0]["message"]


def test_status_rejects_dashed_ids(monkeypatch):
    monkeypatch.setattr(server, "_get_client", lambda: (_ for _ in ()).throw(AssertionError()))
    payload = json.loads(server.update_campaign_status("123-456", "456", "PAUSED"))

    assert payload["error"] is True
    assert "digits only" in payload["details"][0]["message"]


def test_status_pauses_campaign(client):
    payload = json.loads(
        server.update_campaign_status("9303633340", "12977275092", "paused", validate_only=True)
    )

    assert payload["error"] is False
    assert payload["status"] == "PAUSED"
    assert payload["validate_only"] is True
    assert payload["resource_name"] == "customers/9303633340/campaigns/12977275092"
    operation = client.campaigns.calls[0]["operations"][0]
    assert operation.update.status == "PAUSED"
    assert operation.update_mask.paths == ["status"]
    assert client.campaigns.calls[0]["validate_only"] is True


def test_budget_rejects_non_positive_amount(monkeypatch):
    monkeypatch.setattr(server, "_get_client", lambda: (_ for _ in ()).throw(AssertionError()))
    payload = json.loads(server.update_campaign_budget("123", "456", 0))

    assert payload["error"] is True
    assert "positive" in payload["details"][0]["message"]


def test_budget_updates_standard_daily_amount_and_flags_shared_budget(client):
    payload = json.loads(
        server.update_campaign_budget("9303633340", "12977275092", "1200.50")
    )

    assert payload["error"] is False
    assert payload["amount_micros"] == 1_200_500_000
    assert payload["previous_amount_micros"] == 1_500_000_000
    assert payload["explicitly_shared"] is True
    assert payload["budget_id"] == "7"
    assert payload["campaign_name"] == "PMax RMSP"
    operation = client.budgets.calls[0]["operations"][0]
    assert operation.update.amount_micros == 1_200_500_000
    assert operation.update.resource_name == "customers/9303633340/campaignBudgets/7"
    assert operation.update_mask.paths == ["amount_micros"]
    assert "campaign.id = 12977275092" in client.ads.queries[0][1]


def test_budget_rejects_non_standard_type(monkeypatch):
    fake = _Client(_budget_row(budget_type="FIXED_CPA"))
    monkeypatch.setattr(server, "_get_client", lambda: fake)
    payload = json.loads(server.update_campaign_budget("123", "456", 10))

    assert payload["error"] is True
    assert "FIXED_CPA" in payload["details"][0]["message"]
    assert fake.budgets.calls == []
