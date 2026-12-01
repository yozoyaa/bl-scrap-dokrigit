"""Integration tests for the FastAPI mock server in manifest and --no-manifest modes."""

from pathlib import Path

from fastapi.testclient import TestClient

from mock_server.server import create_app


def test_mock_server_manifest_and_fixtures(tmp_path: Path) -> None:
    app = create_app(sample_dir=tmp_path / "sample_data", manifest_enabled=True, reseed=True)
    client = TestClient(app)

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "manifest_enabled": True}

    manifest = client.get("/manifest")
    assert manifest.status_code == 200
    assert "2311500001" in manifest.json()
    assert "2311500967" not in manifest.json()

    # Valid image
    ok_resp = client.get("/dokrigit/2311500001/AKTALAHIR-2311500001.png")
    assert ok_resp.status_code == 200
    assert ok_resp.content.startswith(b"\x89PNG")

    # Trap scenarios
    assert client.get("/dokrigit/2311500967/KTP-2311500967.jpg").status_code == 404

    empty_200 = client.get("/dokrigit/2311500005/KTP-2311500005.jpg")
    assert empty_200.status_code == 200
    assert empty_200.content == b""

    assert client.get("/dokrigit/2311500006/KTP-2311500006.png").status_code == 204

    soft_html = client.get("/dokrigit/2311500007/AKTALAHIR-2311500007.jpg")
    assert soft_html.status_code == 200
    assert "<html" in soft_html.text.lower()

    soft_json = client.get("/dokrigit/2311500007/KTP-2311500007.jpg")
    assert soft_json.status_code == 200
    assert soft_json.json()["data"] is None


def test_mock_server_no_manifest_mode(tmp_path: Path) -> None:
    app = create_app(sample_dir=tmp_path / "sample_data_nm", manifest_enabled=False, reseed=True)
    client = TestClient(app)

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "manifest_enabled": False}

    assert client.get("/manifest").status_code == 404
    assert client.get("/manifest/2311500001").status_code == 404
    assert client.get("/dokrigit/2371500001/KTP-2371500001.jpeg").status_code == 200
