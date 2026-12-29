import pytest
from bunnyui_contract_spike.api import create_app
from fastapi.testclient import TestClient


@pytest.mark.integration
def test_fixture_api_openapi_and_methods() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/api/v1/fixture/publications")
        assert response.status_code == 200
        publications = response.json()
        assert len(publications) == 2
        assert {item["binding"]["native_node_id"] for item in publications} == {
            "native-a",
            "native-b",
        }
        assert all(item["remotely_verified"] is False for item in publications)
        assert client.post("/api/v1/fixture/publications", json={}).status_code == 405
        tools = client.get("/api/v1/fixture/analysis-tools").json()
        assert len(tools) == 7
        assert all(item.startswith("get_") or item == "compare_periods" for item in tools)
        schema = client.get("/openapi.json").json()
        assert "Publication" in schema["components"]["schemas"]
        assert schema["info"]["title"] == "BunnyUI fixture contracts"
