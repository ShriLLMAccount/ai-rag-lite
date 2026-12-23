"""Grounded evidence, provider recovery and durable warning checks."""
from contextlib import closing

from app import create_app
from app.database import connect_db, get_all_preferences
from app.providers.base import InferenceResponse, ProviderTimeoutError
from app.services.chunking import chunk_text
from app.services.citations import citation_labels
from app.services.documents import ingest_document
from app.services.retrieval import retrieve_chunks
from scripts.evaluate import seed
from tests.conftest import login_client


def test_normalized_long_query_and_word_boundaries(app, app_config):
    text = "  " + "blue lanterns dotted the distant ridge. " * 8
    chunks = chunk_text(text, chunk_size=67, overlap=14)
    assert len(chunks) > 3
    for chunk in chunks:
        assert text[chunk.start_char:chunk.end_char] == chunk.content
        assert text[chunk.start_char - 1].isspace()
    with closing(connect_db(app_config.db_path)) as db:
        ingest_document(db, filename="names.md", raw_bytes="\ufeffpâtisserie serves snacks".encode())
        query = " ".join(f"filler{i}" for i in range(50)) + " pâtisserie"
        assert retrieve_chunks(db, query)[0].excerpt == "pâtisserie serves snacks"
        assert retrieve_chunks(db, "snack")[0].document_id == 1
        assert not retrieve_chunks(db, "is the and")


def test_legacy_duplicates_still_selectable(app, app_config):
    with closing(connect_db(app_config.db_path)) as db:
        seed(db)
        create_app(app_config)
        hits = retrieve_chunks(db, "Atlas freight deliveries warehouse")
        assert len(set(h.excerpt for h in hits)) == len(hits)
        assert any("Indigo" in h.excerpt for h in hits)
        assert any("Copper" in h.excerpt for h in hits)
        for doc in (9, 19, 20, 21):
            assert retrieve_chunks(db, "Indigo", document_id=doc)[0].document_id == doc
        assert [h.source_label for h in hits] == [f"S{i+1}" for i in range(len(hits))]


def test_timeout_citations_and_preferences_survive_restart(client, app_config, monkeypatch):
    assert citation_labels("[S1][s2] [s1, S3; s4] [sale] S5 [size 4] [12]") == ("S1", "S2", "S3", "S4")
    headers = {"X-CSRF-Token": login_client(client)}
    with closing(connect_db(app_config.db_path)) as db:
        ingest_document(db, filename="private.txt", raw_bytes=b"Dock 42.")
    assert client.post("/api/settings", headers=headers, json={"theme": "dark", "max_output_tokens": 320}).status_code == 200
    hit = client.post("/api/search", headers=headers, json={"question": "Dock"}).json
    cid = hit["conversation"]["id"]
    provider = client.application.extensions["provider_registry"].get("mock")
    responses = iter([None, "Disagreement [s1, S9]", "Not enough evidence."])
    def generate(req):
        assert req.max_output_tokens == 320 and "private.txt" not in req.context.prompt_text
        text = next(responses)
        if not text:
            raise ProviderTimeoutError("Timeout")
        return InferenceResponse(text=text, provider="mock", model="mock")
    monkeypatch.setattr(provider, "generate", generate)
    def confirm():
        payload = dict(question="Dock", conversation_id=cid, chunk_ids=[hit["sources"][0]["chunk_id"]])
        preview = client.post("/api/inference/preview", json=payload, headers=headers).json["preview"]
        assert preview["max_output_tokens"] == 320
        return client.post("/api/inference/confirm", headers=headers,
                           json={"preview_id": preview["preview_id"], "confirmed": True})
    assert confirm().status_code == 502
    mixed = confirm().json
    assert mixed["cited_labels"] == ["S1"] and mixed["unsupported_citations"] == ["S9"]
    missing = confirm().json
    assert "No recognized" in missing["citation_warning"]
    restarted = create_app(app_config).test_client()
    login_client(restarted)
    messages = restarted.get(f"/api/conversations/{cid}").json["messages"]
    assert messages[-3]["mode"] == "error"
    assert mixed["citation_warning"] in messages[-2]["content"]
    assert missing["citation_warning"] in messages[-1]["content"]
    with closing(connect_db(app_config.db_path)) as db:
        prefs = get_all_preferences(db)
        assert prefs["theme"] == "dark" and prefs["max_output_tokens"] == "320"
