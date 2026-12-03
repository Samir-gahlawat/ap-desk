"""The same checks a browser makes, against the real Flask app."""
import io, json, time
import pytest
from conftest import ROOT


@pytest.fixture()
def client(fresh):
    import app as appmod
    appmod.app.config["TESTING"] = True
    return appmod.app.test_client()


def wait_done(client, rid, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = client.get(f"/api/runs/{rid}").get_json()
        if r["status"] in ("done", "error"):
            return r
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def upload(client, name):
    data = {"file": (io.BytesIO((ROOT / "samples" / f"{name}.pdf").read_bytes()), f"{name}.pdf"), "pace": "0"}
    r = client.post("/api/runs", data=data, content_type="multipart/form-data")
    assert r.status_code == 202, r.data
    return r.get_json()["run_id"]


def test_health_and_config(client):
    assert client.get("/api/health").get_json()["ok"] is True
    cfg = client.get("/api/config").get_json()
    assert cfg["ocr_available"] is True and cfg["tolerance_abs"] == 250


def test_upload_run_and_events_in_order(client):
    rid = upload(client, "01-happy-path-acme")
    run = wait_done(client, rid)
    assert run["decision"] == "APPROVED" and run["result"]["payment"]
    types = [e["type"] for e in run["events"]]
    assert types[0] == "run_start" and types[-1] == "run_end"
    ends = [e["stage"] for e in run["events"] if e["type"] == "stage_end"]
    assert ends == ["receive", "read", "extract", "validate", "vendor", "duplicates", "po", "decide"]
    assert all("result" not in e["data"] for e in run["events"])     # the result is returned once


def test_sse_stream_replays_and_closes_with_result(client):
    rid = upload(client, "01-happy-path-acme")
    wait_done(client, rid)
    body = client.get(f"/api/runs/{rid}/stream").get_data(as_text=True)
    assert "event: run_start" in body and "event: run_end" in body and body.rstrip().endswith("data: {}")
    end = [json.loads(l[6:]) for l in body.splitlines() if l.startswith("data: ") and '"run_end"' in l][0]
    assert end["data"]["result"]["decision"] == "APPROVED"


def test_non_pdf_is_recorded_and_rejected_and_empty_request_is_400(client):
    r = client.post("/api/runs", data={"file": (io.BytesIO(b"hello"), "x.txt"), "pace": "0"}, content_type="multipart/form-data")
    assert r.status_code == 202                      # every submission leaves an audit trail
    run = wait_done(client, r.get_json()["run_id"])
    assert run["decision"] == "REJECTED" and "UNREADABLE_FILE" in run["rule_ids"]
    assert client.post("/api/runs", data={}, content_type="multipart/form-data").status_code == 400


def test_fake_pdf_is_rejected_by_the_process_not_the_server(client):
    r = client.post("/api/runs", data={"file": (io.BytesIO(b"%PDF-1.4 garbage"), "bad.pdf"), "pace": "0"}, content_type="multipart/form-data")
    rid = r.get_json()["run_id"]
    run = wait_done(client, rid)
    assert run["decision"] == "REJECTED" and "UNREADABLE_FILE" in run["rule_ids"]


def test_resolve_flow(client):
    rid = upload(client, "11-missing-number-and-date-greenfield")
    run = wait_done(client, rid)
    assert run["decision"] == "NEEDS_REVIEW" and run["effective_decision"] == "NEEDS_REVIEW"
    # an approved invoice cannot be "resolved"
    ok = upload(client, "01-happy-path-acme"); wait_done(client, ok)
    assert client.post(f"/api/runs/{ok}/resolve", json={"action": "reject"}).status_code in (400, 409)
    # a person approves the review
    r = client.post(f"/api/runs/{rid}/resolve", json={"action": "approve", "note": "number confirmed by phone"})
    assert r.status_code == 200, r.data
    after = client.get(f"/api/runs/{rid}").get_json()
    assert after["effective_decision"] == "APPROVED" and after["decision"] == "NEEDS_REVIEW" and after["resolution"] == "approved"
    # only once
    assert client.post(f"/api/runs/{rid}/resolve", json={"action": "reject"}).status_code in (400, 409)


def test_approve_without_po_needs_a_po(client):
    rid = upload(client, "08-ambiguous-implied-po-greenfield")
    wait_done(client, rid)
    assert client.post(f"/api/runs/{rid}/resolve", json={"action": "approve"}).status_code == 400
    ok = client.post(f"/api/runs/{rid}/resolve", json={"action": "approve", "po_number": "PO-2026-0501"})
    assert ok.status_code == 200, ok.data


def test_stats_and_reset(client):
    for n in ("01-happy-path-acme", "12-blocked-vendor-quickfix"):
        wait_done(client, upload(client, n))
    s = client.get("/api/stats").get_json()
    assert s["total"] == 2 and s["by_decision"]["APPROVED"] == 1 and s["by_decision"]["REJECTED"] == 1
    assert client.post("/api/reset").status_code == 200
    assert client.get("/api/stats").get_json()["total"] == 0
    assert client.get("/api/runs").get_json() == []


def test_pdf_file_is_served_back(client):
    rid = upload(client, "01-happy-path-acme"); wait_done(client, rid)
    r = client.get(f"/api/runs/{rid}/file")
    assert r.status_code == 200 and r.data.startswith(b"%PDF")


def test_unknown_run_is_404(client):
    assert client.get("/api/runs/99999").status_code == 404
