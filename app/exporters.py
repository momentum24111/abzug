"""Archive adapters: Paperless-ngx and Papra.

Both upload a finished PDF and report back a *transport* result. A successful
HTTP call is not yet a document: Paperless returns a task UUID that has to be
polled, Papra returns the created document but runs OCR afterwards. Anything we
cannot confirm is reported as `unknown`, never as success.
"""

from __future__ import annotations

import json
import mimetypes
import os
import ssl
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path


_cfg: dict[str, str] = {}
_tag_cache: dict[str, tuple[float, list[dict]]] = {}
TAG_CACHE_TTL = 30.0
DEFAULT_TAG_COLOR = "#2563EB"


def _tls_context(url: str):
    if url.startswith("https://") and os.environ.get("ABZUG_TLS_INSECURE") == "1":
        return ssl._create_unverified_context()  # noqa: S323 - opt-in, homelab only
    return None


def _auth_headers(target: str) -> dict[str, str]:
    if target == "paperless":
        return {
            "Authorization": f"Token {_get('paperless_token', 'PAPERLESS_TOKEN')}",
            "Accept": "application/json",
        }
    return {"Authorization": f"Bearer {_get('papra_token', 'PAPRA_TOKEN')}"}


def _json_request(
    target: str, method: str, path: str, payload: dict | None = None, timeout: int = 20
) -> tuple[int, str]:
    """JSON-Aufruf an ein Archiv; HTTP-Fehler werden als RuntimeError gemeldet."""
    cfg = targets().get(target)
    if not cfg:
        raise RuntimeError("Ziel nicht konfiguriert")
    headers = _auth_headers(target)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(cfg["url"] + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(
            req, timeout=timeout, context=_tls_context(cfg["url"])
        ) as resp:
            return resp.status, resp.read().decode("utf8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf8", "replace")[:300]
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from None


def configure(cfg: dict | None) -> None:
    """Set the archive configuration that was stored in the web UI."""
    global _cfg
    _cfg = {k: str(v) for k, v in (cfg or {}).items() if v}


def _get(name: str, env: str) -> str:
    return _cfg.get(name) or os.environ.get(env, "")


def _multipart(
    field: str, path: Path, extra: dict[str, str | list[str]], filename: str | None = None
) -> tuple[bytes, str]:
    boundary = "----abzug" + uuid.uuid4().hex
    mime = mimetypes.guess_type(path.name)[0] or "application/pdf"
    parts: list[bytes] = []
    for key, value in extra.items():
        values = value if isinstance(value, list) else [value]
        for item in values:
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n"
                f"{item}\r\n".encode()
            )
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; "
        f"filename=\"{filename or path.name}\"\r\nContent-Type: {mime}\r\n\r\n".encode()
    )
    parts.append(path.read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _post(url: str, data: bytes, ctype: str, headers: dict[str, str], timeout: int):
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", ctype)
    for key, value in headers.items():
        req.add_header(key, value)
    ctx = None
    if url.startswith("https://") and os.environ.get("ABZUG_TLS_INSECURE") == "1":
        ctx = ssl._create_unverified_context()  # noqa: S323 - opt-in, homelab only
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.status, resp.read().decode("utf8", "replace")


def _clean_color(value) -> str:
    text = str(value or "").strip()
    if text.startswith("#") and len(text) in (4, 7):
        return text
    return "#64748B"


def targets() -> dict[str, dict]:
    """Configured export targets, read from the environment at call time."""
    out: dict[str, dict] = {}
    if _get("paperless_url", "PAPERLESS_URL") and _get("paperless_token", "PAPERLESS_TOKEN"):
        out["paperless"] = {
            "label": "Paperless-ngx",
            "url": _get("paperless_url", "PAPERLESS_URL").rstrip("/"),
        }
    if (
        _get("papra_url", "PAPRA_URL")
        and _get("papra_token", "PAPRA_TOKEN")
        and _get("papra_org_id", "PAPRA_ORG_ID")
    ):
        out["papra"] = {
            "label": "Papra",
            "url": _get("papra_url", "PAPRA_URL").rstrip("/"),
        }
    return out


def _papra_org() -> str:
    return _get("papra_org_id", "PAPRA_ORG_ID")


def list_tags(target: str, refresh: bool = False) -> list[dict]:
    """Tags eines Archivs mit Name und Farbe, kurz zwischengespeichert."""
    now = time.time()
    cached = _tag_cache.get(target)
    if not refresh and cached and now - cached[0] < TAG_CACHE_TTL:
        return [dict(t) for t in cached[1]]
    if target == "paperless":
        _, text = _json_request(target, "GET", "/api/tags/?page_size=1000")
        data = json.loads(text)
        rows = data.get("results", []) if isinstance(data, dict) else data
    elif target == "papra":
        _, text = _json_request(
            target, "GET", f"/api/organizations/{_papra_org()}/tags"
        )
        rows = json.loads(text).get("tags", [])
    else:
        raise RuntimeError(f"Unbekanntes Ziel: {target}")
    tags = [
        {
            "id": t.get("id"),
            "name": str(t.get("name") or ""),
            "color": _clean_color(t.get("color")),
        }
        for t in rows
        if isinstance(t, dict) and t.get("id") not in (None, "")
    ]
    tags.sort(key=lambda t: t["name"].casefold())
    _tag_cache[target] = (now, tags)
    return [dict(t) for t in tags]


def create_tag(
    target: str, name: str, color: str = DEFAULT_TAG_COLOR
) -> tuple[dict, bool]:
    """Tag im Archiv anlegen; gibt (Tag, neu_angelegt) zurueck.

    Ein schon vorhandener Name wird nicht doppelt angelegt, sondern der
    bestehende Tag zurueckgegeben (case-insensitiv verglichen).
    """
    clean = " ".join(str(name or "").split())
    if not clean:
        raise ValueError("Name fehlt")
    for tag in list_tags(target, refresh=True):
        if tag["name"].strip().casefold() == clean.casefold():
            return tag, False
    if target == "paperless":
        _, text = _json_request(
            target, "POST", "/api/tags/", {"name": clean, "color": color}
        )
        row = json.loads(text)
    elif target == "papra":
        _, text = _json_request(
            target,
            "POST",
            f"/api/organizations/{_papra_org()}/tags",
            {"name": clean, "color": color},
        )
        row = json.loads(text).get("tag", {})
    else:
        raise RuntimeError(f"Unbekanntes Ziel: {target}")
    tag = {
        "id": row.get("id"),
        "name": str(row.get("name") or clean),
        "color": _clean_color(row.get("color") or color),
    }
    if not tag["id"]:
        raise RuntimeError("Antwort ohne Tag-ID")
    _tag_cache.pop(target, None)
    return tag, True


def upload_paperless(
    pdf: Path, title: str, tag_ids: list | None = None
) -> tuple[str, str]:
    base = _get("paperless_url", "PAPERLESS_URL").rstrip("/")
    extra: dict[str, str | list[str]] = {"title": title}
    if tag_ids:
        # Paperless erwartet Tags beim Upload als mehrfaches Formularfeld.
        extra["tags"] = [str(t) for t in tag_ids]
    body, ctype = _multipart("document", pdf, extra, filename=f"{title}.pdf")
    status, text = _post(
        f"{base}/api/documents/post_document/",
        body,
        ctype,
        {
            "Authorization": f"Token {_get('paperless_token', 'PAPERLESS_TOKEN')}",
            # Keine Versionsnummer im Accept-Header: Paperless 2.17 kennt
            # "version=10" nicht und antwortet mit 406 Not Acceptable.
            "Accept": "application/json",
        },
        timeout=120,
    )
    if status not in (200, 201, 202):
        return "error", f"HTTP {status}: {text[:300]}"
    try:
        task_id = json.loads(text)
    except json.JSONDecodeError:
        task_id = text.strip().strip('"')
    if isinstance(task_id, str) and len(task_id) >= 8:
        return "accepted", f"Paperless-Task {task_id}"
    return "unknown", f"Antwort ohne Task-ID: {text[:200]}"


def upload_papra(pdf: Path, title: str, tag_ids: list | None = None) -> tuple[str, str]:
    base = _get("papra_url", "PAPRA_URL").rstrip("/")
    org = _papra_org()
    body, ctype = _multipart("file", pdf, {"name": title}, filename=f"{title}.pdf")
    status, text = _post(
        f"{base}/api/organizations/{org}/documents",
        body,
        ctype,
        {"Authorization": f"Bearer {_get('papra_token', 'PAPRA_TOKEN')}"},
        timeout=120,
    )
    if status not in (200, 201):
        return "error", f"HTTP {status}: {text[:300]}"
    try:
        doc = json.loads(text).get("document", {})
    except json.JSONDecodeError:
        return "unknown", f"Antwort nicht lesbar: {text[:200]}"
    doc_id = doc.get("id")
    if not doc_id:
        return "unknown", "Antwort ohne Dokument-ID"
    if tag_ids:
        failed = []
        for tag_id in tag_ids:
            try:
                _json_request(
                    "papra",
                    "POST",
                    f"/api/organizations/{org}/documents/{doc_id}/tags",
                    {"tagId": str(tag_id)},
                )
            except Exception as exc:  # noqa: BLE001 - als Teilfehler melden
                failed.append(f"{tag_id}: {exc}")
        if failed:
            return (
                "partial",
                f"Papra-Dokument {doc_id}, aber {len(failed)} Tag(s) nicht gesetzt:"
                f" {failed[0][:160]}",
            )
    return "accepted", f"Papra-Dokument {doc_id}"


def upload(
    target: str, pdf: Path, title: str, tag_ids: list | None = None
) -> tuple[str, str]:
    if target == "paperless":
        return upload_paperless(pdf, title, tag_ids)
    if target == "papra":
        return upload_papra(pdf, title, tag_ids)
    return "error", f"Unbekanntes Ziel: {target}"


def check(target: str) -> tuple[bool, str]:
    """Read-only reachability probe for a target."""
    if target == "paperless":
        missing = [
            name
            for name, value in (
                ("Adresse", _get("paperless_url", "PAPERLESS_URL")),
                ("Token", _get("paperless_token", "PAPERLESS_TOKEN")),
            )
            if not value
        ]
    elif target == "papra":
        missing = [
            name
            for name, value in (
                ("Adresse", _get("papra_url", "PAPRA_URL")),
                ("Organisation", _get("papra_org_id", "PAPRA_ORG_ID")),
                ("Token", _get("papra_token", "PAPRA_TOKEN")),
            )
            if not value
        ]
    else:
        return False, f"unbekanntes Ziel: {target or 'leer'}"
    if missing:
        return False, "es fehlt: " + ", ".join(missing)

    cfg = targets().get(target)
    if not cfg:
        return False, "Konfiguration unvollständig"
    try:
        if target == "paperless":
            # /api/ leitet auf die Login-Seite um; /api/status/ antwortet
            # direkt mit JSON und prueft dabei den Token.
            req = urllib.request.Request(f"{cfg['url']}/api/status/", method="GET")
            req.add_header("Authorization", f"Token {_get('paperless_token', 'PAPERLESS_TOKEN')}")
        else:
            org = _get("papra_org_id", "PAPRA_ORG_ID")
            req = urllib.request.Request(
                f"{cfg['url']}/api/organizations/{org}/documents?pageSize=1",
                method="GET",
            )
            req.add_header("Authorization", f"Bearer {_get('papra_token', 'PAPRA_TOKEN')}")
        with urllib.request.urlopen(req, timeout=15) as resp:
            return True, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return False, f"HTTP {exc.code} – Token wird abgelehnt"
        if exc.code == 404:
            return False, "HTTP 404 – Adresse oder Organisation falsch"
        return False, f"HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001 - shown to the user verbatim
        return False, type(exc).__name__
