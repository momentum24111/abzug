"""Stapelansicht, Tags je Dokument/Ziel und Tag-Export.

Die Archiv-Aufrufe sind gemockt: kein Test spricht mit einem echten Papra
oder Paperless, damit weder Tags noch Dokumente in der Wohnung landen.
"""

from __future__ import annotations

import json

import pytest

import exporters


@pytest.fixture
def papra_ready(main_mod, monkeypatch):
    monkeypatch.setattr(
        main_mod.exporters, "targets", lambda: {"papra": {"label": "Papra", "url": "x"}}
    )
    return main_mod


def test_doc_view_and_tags_persist(client, make_session, papra_ready):
    sid, ids = make_session(4)
    client.post(f"/api/sessions/{sid}/splits", json={"page_id": ids[2]})

    res = client.post(f"/api/sessions/{sid}/doc-view", json={"page_id": ids[0], "collapsed": True})
    assert res.status_code == 200
    assert res.json()["collapsed"] == [ids[0]]

    res = client.post(
        f"/api/sessions/{sid}/doc-tags",
        json={"page_id": ids[0], "target": "papra", "tag_ids": ["tag_b", "tag_a", "tag_b"]},
    )
    assert res.status_code == 200
    data = client.get(f"/api/sessions/{sid}").json()
    assert data["collapsed"] == [ids[0]]
    assert data["doc_tags"] == [
        {"page_id": ids[0], "target": "papra", "tag_ids": ["tag_b", "tag_a"]}
    ]

    # Aufklappen und leeren entfernt die Eintraege wieder.
    client.post(f"/api/sessions/{sid}/doc-view", json={"page_id": ids[0], "collapsed": False})
    client.post(
        f"/api/sessions/{sid}/doc-tags",
        json={"page_id": ids[0], "target": "papra", "tag_ids": []},
    )
    data = client.get(f"/api/sessions/{sid}").json()
    assert data["collapsed"] == []
    assert data["doc_tags"] == []


def test_doc_view_and_tags_reject_foreign_page_and_unknown_target(
    client, make_session, papra_ready
):
    sid, ids = make_session(2)
    other_sid, other_ids = make_session(2)
    assert client.post(
        f"/api/sessions/{sid}/doc-view", json={"page_id": other_ids[0], "collapsed": True}
    ).status_code == 404
    assert client.post(
        f"/api/sessions/{sid}/doc-tags",
        json={"page_id": ids[0], "target": "papra", "tag_ids": ["a"]},
    ).status_code == 200
    assert client.post(
        f"/api/sessions/{sid}/doc-tags",
        json={"page_id": other_ids[0], "target": "papra", "tag_ids": ["a"]},
    ).status_code == 404
    assert client.post(
        f"/api/sessions/{sid}/doc-tags",
        json={"page_id": ids[0], "target": "paperless", "tag_ids": ["a"]},
    ).status_code == 400


def test_tags_endpoints_wrap_exporter(client, papra_ready, monkeypatch):
    called = {}

    def fake_list(target, refresh=False):
        called["list"] = (target, refresh)
        return [{"id": "tag_1", "name": "jahr:2026", "color": "#16A34A"}]

    def fake_create(target, name, color="#2563EB"):
        called["create"] = (target, name, color)
        return {"id": "tag_2", "name": name, "color": color}, True

    monkeypatch.setattr(papra_ready.exporters, "list_tags", fake_list)
    monkeypatch.setattr(papra_ready.exporters, "create_tag", fake_create)

    res = client.get("/api/tags", params={"target": "papra", "refresh": 1})
    assert res.status_code == 200
    assert res.json()["tags"][0]["color"] == "#16A34A"
    assert called["list"] == ("papra", True)

    res = client.post("/api/tags", json={"target": "papra", "name": "  neu   tag "})
    assert res.status_code == 200
    assert res.json()["created"] is True
    assert called["create"] == ("papra", "neu tag", "#2563EB")

    assert client.get("/api/tags", params={"target": "paperless"}).status_code == 400
    assert client.post("/api/tags", json={"target": "papra", "name": "  "}).status_code == 400


def test_export_sends_tags_of_each_document_leader(
    client, make_session, papra_ready, monkeypatch
):
    sid, ids = make_session(4)
    papra_ready.store.set_split(sid, ids[2], True)
    papra_ready.store.set_doc_tags(sid, ids[0], "papra", ["tag_a"])
    papra_ready.store.set_doc_tags(sid, ids[2], "papra", ["tag_b"])
    monkeypatch.setattr(papra_ready, "build_pdf", lambda files: b"%PDF-1.4\n")
    calls = []

    def fake_upload(target, pdf, title, tag_ids=None):
        calls.append((target, title, list(tag_ids or [])))
        return "accepted", f"ok {title}"

    monkeypatch.setattr(papra_ready.exporters, "upload", fake_upload)

    res = client.post(
        "/api/export/pages",
        json={"page_ids": ids, "target": "papra", "name": "Scan"},
    )
    assert res.status_code == 200
    assert res.json()["status"] == "accepted"
    assert [(t, tags) for _target, t, tags in calls] == [
        ("Scan 1", ["tag_a"]),
        ("Scan 2", ["tag_b"]),
    ]

    # Auswahl mitten im ersten Dokument: Tags haengen an der ersten Seite
    # des ganzen Dokuments, nicht an der Auswahl.
    calls.clear()
    res = client.post(
        "/api/export/pages",
        json={"page_ids": [ids[1]], "target": "papra", "name": "Scan"},
    )
    assert res.status_code == 200
    assert calls == [("papra", "Scan", ["tag_a"])]


def test_export_partial_keeps_pages_unexported(
    client, make_session, papra_ready, monkeypatch
):
    sid, ids = make_session(2)
    papra_ready.store.set_doc_tags(sid, ids[0], "papra", ["tag_a"])
    monkeypatch.setattr(papra_ready, "build_pdf", lambda files: b"%PDF-1.4\n")
    monkeypatch.setattr(
        papra_ready.exporters,
        "upload",
        lambda target, pdf, title, tag_ids=None: ("partial", "Dokument da, Tag fehlt"),
    )
    res = client.post(
        "/api/export/pages", json={"page_ids": ids, "target": "papra", "name": "Scan"}
    )
    assert res.json()["status"] == "partial"
    assert "Tag fehlt" in res.json()["message"]
    assert papra_ready.store.get_page(ids[0])["exported"] == 0


def test_multipart_repeats_tags_field(tmp_path):
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    body, ctype = exporters._multipart(
        "document", pdf, {"title": "T", "tags": ["11", "22"]}, filename="T.pdf"
    )
    assert ctype.startswith("multipart/form-data; boundary=")
    assert body.count(b'name="tags"') == 2
    assert b"\r\n\r\n11\r\n" in body and b"\r\n\r\n22\r\n" in body
    assert b'filename="T.pdf"' in body


def test_upload_papra_attaches_tags_after_upload(tmp_path, monkeypatch):
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    monkeypatch.setattr(exporters, "_cfg", {})
    monkeypatch.setenv("PAPRA_URL", "http://papra.test")
    monkeypatch.setenv("PAPRA_TOKEN", "tok")
    monkeypatch.setenv("PAPRA_ORG_ID", "org_1")
    monkeypatch.setattr(
        exporters, "_post", lambda *a, **k: (201, json.dumps({"document": {"id": "doc_9"}}))
    )
    calls = []

    def fake_json(target, method, path, payload=None, timeout=20):
        calls.append((target, method, path, payload))
        return 204, ""

    monkeypatch.setattr(exporters, "_json_request", fake_json)
    status, message = exporters.upload_papra(pdf, "Scan", ["tag_a", "tag_b"])
    assert status == "accepted"
    assert "doc_9" in message
    assert [c[2] for c in calls] == [
        "/api/organizations/org_1/documents/doc_9/tags",
        "/api/organizations/org_1/documents/doc_9/tags",
    ]
    assert [c[3]["tagId"] for c in calls] == ["tag_a", "tag_b"]


def test_upload_papra_reports_partial_when_tag_fails(tmp_path, monkeypatch):
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    monkeypatch.setattr(exporters, "_cfg", {})
    monkeypatch.setenv("PAPRA_URL", "http://papra.test")
    monkeypatch.setenv("PAPRA_TOKEN", "tok")
    monkeypatch.setenv("PAPRA_ORG_ID", "org_1")
    monkeypatch.setattr(
        exporters, "_post", lambda *a, **k: (201, json.dumps({"document": {"id": "doc_9"}}))
    )

    def fake_json(target, method, path, payload=None, timeout=20):
        raise RuntimeError("HTTP 404: Tag not found")

    monkeypatch.setattr(exporters, "_json_request", fake_json)
    status, message = exporters.upload_papra(pdf, "Scan", ["tag_a"])
    assert status == "partial"
    assert "doc_9" in message and "Tag" in message


def test_create_tag_papra_reuses_existing_and_sends_color(monkeypatch):
    monkeypatch.setattr(exporters, "_cfg", {})
    monkeypatch.setenv("PAPRA_URL", "http://papra.test")
    monkeypatch.setenv("PAPRA_TOKEN", "tok")
    monkeypatch.setenv("PAPRA_ORG_ID", "org_1")
    monkeypatch.setattr(exporters, "_tag_cache", {})
    posts = []

    def fake_json(target, method, path, payload=None, timeout=20):
        if method == "GET":
            return 200, json.dumps(
                {"tags": [{"id": "tag_1", "name": "Jahr:2026", "color": "#16A34A"}]}
            )
        posts.append((path, payload))
        return 200, json.dumps(
            {"tag": {"id": "tag_2", "name": payload["name"], "color": payload["color"]}}
        )

    monkeypatch.setattr(exporters, "_json_request", fake_json)

    tag, created = exporters.create_tag("papra", "jahr:2026")
    assert created is False and tag["id"] == "tag_1"
    assert posts == []

    tag, created = exporters.create_tag("papra", "neu")
    assert created is True and tag["color"] == "#2563EB"
    assert posts == [("/api/organizations/org_1/tags", {"name": "neu", "color": "#2563EB"})]


def test_list_tags_paperless_reads_paginated_results(monkeypatch):
    monkeypatch.setattr(exporters, "_cfg", {})
    monkeypatch.setenv("PAPERLESS_URL", "http://paperless.test")
    monkeypatch.setenv("PAPERLESS_TOKEN", "tok")
    monkeypatch.setattr(exporters, "_tag_cache", {})
    monkeypatch.setattr(
        exporters,
        "_json_request",
        lambda target, method, path, payload=None, timeout=20: (
            200,
            json.dumps(
                {
                    "count": 2,
                    "results": [
                        {"id": 2, "name": "Steuer", "color": "#123456"},
                        {"id": 1, "name": "Ablage", "color": None},
                    ],
                }
            ),
        ),
    )
    tags = exporters.list_tags("paperless", refresh=True)
    assert tags == [
        {"id": 1, "name": "Ablage", "color": "#64748B"},
        {"id": 2, "name": "Steuer", "color": "#123456"},
    ]
