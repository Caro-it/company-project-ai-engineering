"""POST /knowledge/query (Hito 7 — RAG). El pipeline se sustituye: sin Qdrant ni LLM."""
from app.routers import knowledge


def test_query_devuelve_solo_answer(client, auth_headers, monkeypatch):
    llamadas = []

    def fake_query(question: str) -> str:
        llamadas.append(question)
        return "El programa de 8 semanas parte de 6.200 USD.\nFuente: pricing-model / Formación corporativa"

    monkeypatch.setattr(knowledge.rag, "query", fake_query)
    response = client.post(
        "/knowledge/query",
        json={"question": "  ¿Cuánto cuesta un programa de 8 semanas?  "},
        headers=auth_headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"answer"}  # ni chunks, ni scores, ni ids
    assert "6.200 USD" in body["answer"]
    assert llamadas == ["¿Cuánto cuesta un programa de 8 semanas?"]


def test_query_exige_token(client):
    response = client.post("/knowledge/query", json={"question": "¿Qué incluye el headhunting?"})
    assert response.status_code == 401


def test_query_pregunta_vacia_es_422(client, auth_headers, monkeypatch):
    monkeypatch.setattr(knowledge.rag, "query", lambda q: "no debería llamarse")
    for question in ["", "  ", "a"]:
        response = client.post("/knowledge/query", json={"question": question}, headers=auth_headers)
        assert response.status_code == 422


def test_fallo_del_pipeline_es_503_sin_detalles_internos(client, auth_headers, monkeypatch):
    def boom(_question: str) -> str:
        raise ConnectionError("qdrant://localhost:6333 refused")

    monkeypatch.setattr(knowledge.rag, "query", boom)
    response = client.post(
        "/knowledge/query", json={"question": "¿Qué pasa si la terna no me convence?"}, headers=auth_headers
    )
    assert response.status_code == 503
    assert "qdrant" not in response.text.lower()
