"""Tests for full-text search (`/search`, `/api/search`) and favicon assets."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from maalula_glosser.editor import search as SR
from maalula_glosser.editor import store as store_module
from maalula_glosser.editor.app import create_app


def _client(tmp_path: Path, monkeypatch) -> TestClient:
    monkeypatch.setenv("GLOSSER_PROFILE", "flex")
    monkeypatch.setenv("MAALULA_STATE_DIR", str(tmp_path / "state"))
    return TestClient(create_app(Path("."), warm=False))


def _create(client: TestClient, title: str, text: str, translation: str = "") -> tuple[str, dict]:
    created = client.post(
        "/api/documents",
        json={"title": title, "text": text, "translation": translation},
    )
    assert created.status_code == 200
    did = created.json()["document_id"]
    doc = client.get(f"/api/documents/{did}").json()
    return did, doc


def _claim(client: TestClient, did: str, client_id: str = "tester") -> None:
    res = client.post(
        f"/api/documents/{did}/lock/claim",
        json={"client_id": client_id, "name": "Tester"},
    )
    assert res.status_code == 200


def _count_session_reads(monkeypatch) -> list[str]:
    reads: list[str] = []
    original = store_module.read_json

    def counting(path, default=None):
        reads.append(Path(path).stem)
        return original(path, default)

    monkeypatch.setattr(store_module, "read_json", counting)
    return reads


def test_fold_and_highlight_spans_handle_turoyo_diacritics_and_cyrillic():
    text = "B̥šayno, k̇urmanǧí b̚ Mārbobo — ёлка и мой дом"
    spans = SR.find_highlight_spans(text, ["bsayno", "kurmangi", "marbobo", "елка"])
    extracted = [text[s:e] for s, e in spans]
    assert extracted == ["B̥šayno", "k̇urmanǧí", "Mārbobo", "ёлка"]

    # Cyrillic й must remain distinct from и even with ignore_diacritics=True.
    assert SR.find_highlight_spans("мой дом", ["мои"], ignore_diacritics=True) == []
    assert SR.find_highlight_spans("мой дом", ["мой"], ignore_diacritics=True) == [[0, 3]]

    # Exact diacritic mode distinguishes ḥ vs h, while still folding subscript ring.
    assert SR.find_highlight_spans("ḥzèlilux", ["hzelilux"], ignore_diacritics=False) == []
    assert SR.find_highlight_spans("ḥzèlilux", ["ḥzèlilux"], ignore_diacritics=False) == [[0, 8]]
    assert SR.find_highlight_spans("B̥šayno", ["bšayno"], ignore_diacritics=False) == [[0, 7]]


def test_parse_query_handles_phrases_and_deduplication():
    assert SR.parse_query('  "naqqa ḥreto"  bayto  BAYTO  ') == ["naqqa ḥreto", "bayto"]
    assert SR.parse_query("") == []


def test_favicon_routes_and_all_templates(tmp_path: Path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    did, _doc = _create(client, "Favicon Doc", "latwa")

    svg = client.get("/static/favicon.svg")
    assert svg.status_code == 200
    assert "image/svg+xml" in svg.headers["content-type"]
    assert "<svg" in svg.text

    static_ico = client.get("/static/favicon.ico")
    assert static_ico.status_code == 200
    assert len(static_ico.content) > 22

    root_ico = client.get("/favicon.ico")
    assert root_ico.status_code == 200
    assert "icon" in root_ico.headers["content-type"]

    for path in ("/", "/search", "/labels", "/senses", "/guide", "/stats", f"/doc/{did}"):
        page = client.get(path)
        assert page.status_code == 200, path
        assert 'href="/static/favicon.svg"' in page.text, path
        assert 'href="/static/favicon.ico"' in page.text, path
        if path != "/search":
            assert 'href="/search"' in page.text, path


def test_full_text_search_fields_phrases_diacritics_and_notes(tmp_path: Path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    did, doc = _create(
        client,
        "Search Fixture",
        "Ono b̚ Mārbobo ḥzèlilux.\nB̥šayno aṯutu.",
        "I saw you in Marbobo.\nWelcome home.",
    )
    _claim(client, did)

    sent0 = doc["sentences"][0]
    tok0 = sent0["tokens"][0]
    morph0 = tok0["morphemes"][0]

    # Set a distinctive gloss and add a comment + discussion on sentence 0.
    patch_res = client.patch(
        f"/api/documents/{did}/morphemes/{morph0['morph_id']}",
        json={"gloss": "UNIQGLOSS.1SG", "reusable": False},
        headers={"x-editor-client": "tester"},
    )
    assert patch_res.status_code == 200

    comment_res = client.post(
        f"/api/documents/{did}/comments",
        json={"token_id": tok0["token_id"], "text": "Примечание про ёлку"},
        headers={"x-editor-client": "tester"},
    )
    assert comment_res.status_code == 200

    disc_res = client.post(
        f"/api/documents/{did}/discussions",
        json={"token_id": tok0["token_id"], "author": "Мария", "text": "Уникальное обсуждение"},
        headers={"x-editor-client": "tester"},
    )
    assert disc_res.status_code == 200

    # Diacritic-insensitive source search scoped to our document.
    res = client.get("/api/search", params={"q": "marbobo hzelilux", "doc": did}).json()
    assert res["total"] == 1
    hit = res["hits"][0]
    assert hit["document_id"] == did
    assert hit["sentence_id"] == sent0["sentence_id"]
    assert hit["block"] == 1
    assert "source" in hit["matched_fields"]
    assert "translation" in hit["matched_fields"]
    assert [hit["source"][s:e] for s, e in hit["highlights"]["source"]] == ["Mārbobo", "ḥzèlilux"]

    # Exact diacritic mode rejects missing diacritics in source-only field.
    exact_miss = client.get(
        "/api/search",
        params={"q": "hzelilux", "field": "source", "doc": did, "fold": "false"},
    ).json()
    assert exact_miss["total"] == 0

    exact_hit = client.get(
        "/api/search",
        params={"q": "ḥzèlilux", "field": "source", "doc": did, "fold": "false"},
    ).json()
    assert exact_hit["total"] == 1

    # Quoted phrase search.
    phrase_hit = client.get(
        "/api/search", params={"q": '"Welcome home"', "field": "translation", "doc": did}
    ).json()
    assert phrase_hit["total"] == 1
    assert phrase_hit["hits"][0]["block"] == 2

    phrase_miss = client.get(
        "/api/search", params={"q": '"home Welcome"', "field": "translation", "doc": did}
    ).json()
    assert phrase_miss["total"] == 0

    # Gloss field search.
    gloss_hit = client.get(
        "/api/search", params={"q": "uniqgloss", "field": "glosses", "doc": did}
    ).json()
    assert gloss_hit["total"] == 1
    assert gloss_hit["hits"][0]["matched_fields"] == ["glosses"]

    # Notes (comments + discussions, with ё/е folding).
    note_hit = client.get(
        "/api/search", params={"q": "елку уникальное", "field": "notes", "doc": did}
    ).json()
    assert note_hit["total"] == 1
    assert note_hit["hits"][0]["matched_fields"] == ["notes"]


def test_search_reuses_cache_and_reparses_only_edited_document(tmp_path: Path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    did1, doc1 = _create(client, "Doc One", "alphaone", "first line")
    did2, _doc2 = _create(client, "Doc Two", "betatwo", "second line")
    _claim(client, did1)

    # First search warms search summaries across the store.
    first = client.get("/api/search", params={"q": "alphaone"}).json()
    assert any(h["document_id"] == did1 for h in first["hits"])

    # Subsequent search reads zero session files from disk.
    reads = _count_session_reads(monkeypatch)
    second = client.get("/api/search", params={"q": "betatwo"}).json()
    assert any(h["document_id"] == did2 for h in second["hits"])
    assert reads == []

    # Editing doc1 invalidates only doc1's cache entry, never doc2 or bundled docs.
    sid1 = doc1["sentences"][0]["sentence_id"]
    upd = client.patch(
        f"/api/documents/{did1}/sentences/{sid1}/translation",
        json={"text": "freshly edited needlephrase"},
        headers={"x-editor-client": "tester"},
    )
    assert upd.status_code == 200

    reads_after_edit = _count_session_reads(monkeypatch)
    third = client.get("/api/search", params={"q": "needlephrase"}).json()
    assert third["total"] == 1
    assert third["hits"][0]["document_id"] == did1
    # Only did1 was re-parsed (once for list row + once for search summary at most).
    assert set(reads_after_edit) == {did1}


def test_warm_summaries_reads_each_session_once(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MAALULA_STATE_DIR", str(tmp_path / "state"))
    store = store_module.SessionStore(Path("."))
    # Seed a clean isolated sessions directory with two synthetic sessions.
    store.dir = tmp_path / "sessions"
    store.dir.mkdir()
    for did, title, line in (
        ("edoc_a", "Alpha", "Mārbobo yawmo"),
        ("edoc_b", "Beta", "B̥šayno bayto"),
    ):
        store.save({
            "schema": "maalula.editor.v1",
            "document_id": did,
            "title": title,
            "created": "2026-11-30T00:00:00+00:00",
            "updated": "2026-11-30T00:00:00+00:00",
            "sentences": [{
                "sentence_id": f"s_{did}",
                "source_line": line,
                "translation": title,
                "tokens": [],
                "comments": [],
                "discussions": [],
            }],
        })

    reads = _count_session_reads(monkeypatch)
    store.warm_summaries({
        "review-lines": lambda doc: {"title": doc.get("title"), "lines": ()},
        SR.SEARCH_SUMMARY_KIND: SR.build_document_index,
    })
    assert sorted(reads) == ["edoc_a", "edoc_b"]

    # Listing, review summary, and search all hit warm caches with zero disk reads.
    reads.clear()
    assert len(store.list()) == 2
    assert store.summary("edoc_a", "review-lines", lambda _d: None)["title"] == "Alpha"
    res = SR.search_documents(store, "marbobo")
    assert res["total"] == 1
    assert res["hits"][0]["document_id"] == "edoc_a"
    assert reads == []

