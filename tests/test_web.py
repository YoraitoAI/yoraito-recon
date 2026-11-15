"""Tests for yoraito-recon web app."""

import sys
from pathlib import Path

sys.path.insert(0, "src")

from fastapi.testclient import TestClient
from yoraito_recon.web.app import app

client = TestClient(app)


def test_health():
    response = client.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"


def test_index_page():
    response = client.get("/")
    assert response.status_code == 200
    assert "yoraito-recon" in response.text


def test_ingest_and_match(tmp_path):
    import io
    csv_a = "Date,Amount,Reference,Vendor\n2026-01-15,1000.00,INV-001,Acme\n"
    csv_b = "Date,Amount,Reference,Vendor\n2026-01-15,1000.00,INV-001,Acme\n"
    path_a = tmp_path / "a.csv"
    path_b = tmp_path / "b.csv"
    path_a.write_text(csv_a)
    path_b.write_text(csv_b)

    with open(path_a, "rb") as fa:
        res_a = client.post("/api/ingest", data={"source_type": "gl", "source_name": "GL"},
                            files={"file": ("a.csv", fa, "text/csv")})
    assert res_a.status_code == 200
    data_a = res_a.json()
    assert data_a["record_count"] == 1

    with open(path_b, "rb") as fb:
        res_b = client.post("/api/ingest", data={"source_type": "bank", "source_name": "Bank"},
                            files={"file": ("b.csv", fb, "text/csv")})
    assert res_b.status_code == 200

    res_match = client.post("/api/match")
    assert res_match.status_code == 200
    data = res_match.json()
    assert data["match_groups"] >= 1
    assert data["match_rate"] == 100.0


def test_summary():
    response = client.get("/api/summary")
    assert response.status_code == 200


def test_suggest_columns():
    import io
    csv_content = "Date,Amount,Reference,Vendor\n2026-01-15,1000.00,INV-001,Acme\n"
    response = client.post("/api/suggest-columns", files={"file": ("test.csv", io.BytesIO(csv_content.encode()), "text/csv")})
    assert response.status_code == 200
    data = response.json()
    assert "headers" in data
    assert "auto_detected" in data


def test_anomalies():
    response = client.get("/api/anomalies")
    assert response.status_code == 200
    data = response.json()
    assert "anomalies" in data
