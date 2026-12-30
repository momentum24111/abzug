"""Geraete-Einstellungen: Duplex-Drehung und Standardquelle je Scanner.

Die Rueckseiten-Drehung war eine globale Umgebungsvariable
(ABZUG_DUPLEX_ROTATE_BACK). Fuer Zwei-Durchgang-Scanner (Epson) richtig,
fuer Wendeeinzug-Duplex (Brother) falsch. Jetzt stellt man je Geraet ein,
welche Seiten (ungerade/gerade) um 180 Grad gedreht werden.
"""

from __future__ import annotations

import json
import threading

import scanner


def test_rotates_page_per_device_defaults(monkeypatch):
    main = __import__("main")
    monkeypatch.setenv("ABZUG_DUPLEX_ROTATE_BACK", "1")
    # Alte Konfiguration ohne Felder: wie bisher gerade Seiten drehen.
    assert main._device_rotates_page(None, 1) is False
    assert main._device_rotates_page(None, 2) is True
    # Ausdruecklich aus (Brother): nichts drehen.
    dev = {"rotate_odd": False, "rotate_even": False}
    assert main._device_rotates_page(dev, 1) is False
    assert main._device_rotates_page(dev, 2) is False
    # Ungerade an, gerade aus.
    dev = {"rotate_odd": True, "rotate_even": False}
    assert [main._device_rotates_page(dev, n) for n in (1, 2, 3, 4)] == [True, False, True, False]


def test_device_api_stores_options(client, monkeypatch):
    monkeypatch.setattr(scanner, "write_airscan_conf", lambda items: None)
    r = client.post("/api/devices", json={"name": "Brother", "url": "https://10.0.0.9/eSCL/"})
    assert r.status_code == 200
    dev_id = r.json()["devices"][0]["id"]
    r = client.put(
        f"/api/devices/{dev_id}",
        json={"rotate_odd": False, "rotate_even": False, "default_source": "adf"},
    )
    assert r.status_code == 200
    dev = r.json()["devices"][0]
    assert (dev["rotate_odd"], dev["rotate_even"], dev["default_source"]) == (False, False, "adf")
    assert dev["reverse_pages"] is False
    # Seitenreihenfolge umdrehen laesst sich je Geraet setzen.
    r = client.put(f"/api/devices/{dev_id}", json={"reverse_pages": True})
    assert r.status_code == 200 and r.json()["devices"][0]["reverse_pages"] is True
    # Einzelnes Feld aendern laesst die anderen in Ruhe und Name/URL bleiben.
    r = client.put(f"/api/devices/{dev_id}", json={"rotate_even": True})
    assert r.status_code == 200
    dev = r.json()["devices"][0]
    assert (dev["name"], dev["rotate_even"], dev["default_source"]) == ("Brother", True, "adf")
    # Unbekannte Quelle wird abgelehnt.
    assert client.put(f"/api/devices/{dev_id}", json={"default_source": "photo"}).status_code == 400


def test_default_source_is_preselected(client, monkeypatch):
    monkeypatch.setattr(scanner, "write_airscan_conf", lambda items: None)
    client.post("/api/devices", json={"name": "A", "url": "https://10.0.0.1/eSCL/", "default_source": "flatbed"})
    assert client.get("/api/settings").json()["scan"]["source"] == "flatbed"
    b = client.post("/api/devices", json={"name": "B", "url": "https://10.0.0.2/eSCL/"}).json()
    bid = next(d["id"] for d in b["devices"] if d["name"] == "B")
    client.put("/api/devices/active", json={"id": bid})
    # B hat keine Vorgabe: aktuelle Quelle bleibt stehen.
    assert client.get("/api/settings").json()["scan"]["source"] == "flatbed"
    client.put(f"/api/devices/{bid}", json={"default_source": "adf"})
    # Aktiver Scanner mit Standardquelle waehlt sie sofort vor.
    assert client.get("/api/settings").json()["scan"]["source"] == "adf"


def test_sources_endpoint_and_rejected_default_source(client, monkeypatch):
    monkeypatch.setattr(scanner, "write_airscan_conf", lambda items: None)
    r = client.post("/api/devices", json={"name": "Brother", "url": "https://10.0.0.8/eSCL/"})
    dev_id = next(d["id"] for d in r.json()["devices"] if d["name"] == "Brother")
    caps = {"adf": "ADF", "adf-duplex": "ADF Duplex"}
    monkeypatch.setattr(scanner, "source_caps", lambda *a, **k: caps)
    # Gecachte Faehigkeiten: nur Einzug/Duplex, kein Flachbett.
    import time as _time

    scanner._CAPS[("escl", "https://10.0.0.8/eSCL/")] = (caps, _time.time())
    res = client.get(f"/api/devices/{dev_id}/sources").json()
    assert res["sources"] == ["adf", "adf-duplex"]
    # Flachbett als Standardquelle wird abgelehnt, Einzug erlaubt.
    r = client.put(f"/api/devices/{dev_id}", json={"default_source": "flatbed"})
    assert r.status_code == 400
    r = client.put(f"/api/devices/{dev_id}", json={"default_source": "adf"})
    assert r.status_code == 200
    dev = next(d for d in client.get("/api/devices").json()["devices"] if d["id"] == dev_id)
    assert dev["default_source"] == "adf"
    assert dev["sources"] == ["adf", "adf-duplex"]


def test_reverse_pages_setting(main_mod, store, monkeypatch):
    """Geraete-Option reverse_pages: neue Seiten kommen umgekehrt hinter die alten."""
    monkeypatch.setattr(scanner, "write_airscan_conf", lambda items: None)

    def fake_scan(**kwargs):
        for n in range(6):
            page = kwargs["target_dir"] / f"p-{n}.jpg"
            page.write_bytes(b"")
            kwargs["on_page"](page)
        return {"device": "airscan:e0:X", "pages": 6, "returncode": 0, "error": None,
                "empty_feeder": False, "log": ""}

    monkeypatch.setattr(scanner, "scan", fake_scan)
    monkeypatch.setattr(main_mod, "_use_active_device", lambda: None)
    monkeypatch.setattr(main_mod, "_device_arg", lambda: "airscan:e0:X")
    dev = {"id": "brother", "name": "Brother", "url": "https://10.0.0.9/eSCL/",
           "rotate_odd": False, "rotate_even": False, "reverse_pages": True}
    store.set_settings({"devices": json.dumps([dev]), "active_device": "brother"})
    # Bestehender Vorgang mit drei Seiten: sie bleiben vorne.
    sid = store.create_session("adf-duplex", 300, "Color")
    old_ids = []
    for n in range(3):
        path = store.session_dir(sid) / f"old-{n}.jpg"
        path.write_bytes(b"")
        old_ids.append(store.add_page(sid, path))
    store.set_session(sid, "done", "3 Seiten")

    main_mod._run_scan(sid, "adf-duplex", 300, "Color", 6, threading.Event(), {}, new_session=False)
    pages = store.get_session(sid)["pages"]
    assert [p["id"] for p in pages[:3]] == old_ids
    # Die sechs neuen (Dateiname endet auf -001 … -006 je Lauf) stehen umgekehrt dahinter.
    suffixes = [p["file"].rsplit("-", 1)[1] for p in pages[3:]]
    assert suffixes == ["006.jpg", "005.jpg", "004.jpg", "003.jpg", "002.jpg", "001.jpg"]


def test_scan_rotates_per_device(main_mod, store, monkeypatch):
    """Duplex mit geraete-eigenen Schaltern: gerade aus -> keine 180-Grad-Drehung."""
    monkeypatch.setattr(scanner, "write_airscan_conf", lambda items: None)
    monkeypatch.setenv("ABZUG_DUPLEX_ROTATE_BACK", "1")

    def fake_scan(**kwargs):
        for _ in range(2):
            page = kwargs["target_dir"] / "p-0001.jpg"
            page.write_bytes(b"")
            kwargs["on_page"](page)
        return {"device": "airscan:e0:X", "pages": 2, "returncode": 0, "error": None,
                "empty_feeder": False, "log": ""}

    monkeypatch.setattr(scanner, "scan", fake_scan)
    monkeypatch.setattr(main_mod, "_use_active_device", lambda: None)
    monkeypatch.setattr(main_mod, "_device_arg", lambda: "airscan:e0:X")
    dev = {"id": "brother", "name": "Brother", "url": "https://10.0.0.9/eSCL/",
           "rotate_odd": False, "rotate_even": False}
    store.set_settings({"devices": json.dumps([dev]), "active_device": "brother"})

    sid = store.create_session("adf-duplex", 300, "Color")
    main_mod._run_scan(sid, "adf-duplex", 300, "Color", 2, threading.Event(), {})
    pages = store.get_session(sid)["pages"]
    assert [p["rotation"] for p in pages] == [0, 0]

    # Mit "gerade Seiten drehen" (Epson): Seite 2 um 180 Grad.
    dev["rotate_even"] = True
    store.set_settings({"devices": json.dumps([dev]), "active_device": "brother"})
    sid = store.create_session("adf-duplex", 300, "Color")
    main_mod._run_scan(sid, "adf-duplex", 300, "Color", 2, threading.Event(), {})
    pages = store.get_session(sid)["pages"]
    assert [p["rotation"] for p in pages] == [0, 180]
