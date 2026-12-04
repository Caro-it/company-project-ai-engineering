"""Pruebas unitarias del RAG de Nexova (Hito 7). Sin Qdrant en vivo ni LLM.

Ejecutar desde la raíz del monorepo:

    uv run --project services/api python -m pytest tests/pipelines/test_rag.py
"""
from types import SimpleNamespace

import pytest

from data.pipelines import rag as pipeline
from data.process import rag as process


def _hit(score: float, **payload) -> SimpleNamespace:
    """Imita un ScoredPoint de Qdrant (solo usamos .score y .payload)."""
    base = {"company": "nexova", "source_document": "pricing-model", "section": "s", "text": "t"}
    return SimpleNamespace(id="x", score=score, payload={**base, **payload})


@pytest.fixture
def fake_embed(monkeypatch):
    calls = []

    def _embed(text: str) -> list[float]:
        calls.append(text)
        return [0.1, 0.2, 0.3]

    monkeypatch.setattr(pipeline, "embed", _embed)
    return calls


# ---------------------------------------------------------------------------
# retrieve()
# ---------------------------------------------------------------------------


def test_retrieve_excluye_resultados_bajo_min_score(monkeypatch, fake_embed):
    hits = [_hit(0.82, text="a"), _hit(0.61, text="b"), _hit(0.30, text="c")]
    monkeypatch.setattr(pipeline, "_search", lambda vector, limit: hits)

    result = pipeline.retrieve("¿Cuánto cuesta el headhunting?", k=5, min_score=0.6)

    assert [chunk["text"] for chunk in result] == ["a", "b"]


def test_retrieve_puede_devolver_menos_de_k(monkeypatch, fake_embed):
    hits = [_hit(0.9, text="único"), _hit(0.2), _hit(0.1)]
    monkeypatch.setattr(pipeline, "_search", lambda vector, limit: hits)

    result = pipeline.retrieve("pregunta", k=3, min_score=0.5)

    assert len(result) == 1 < 3


def test_retrieve_lista_vacia_si_nada_supera_el_umbral(monkeypatch, fake_embed):
    monkeypatch.setattr(pipeline, "_search", lambda vector, limit: [_hit(0.2), _hit(0.1)])
    assert pipeline.retrieve("¿Qué tiempo hace en Valencia?", min_score=0.5) == []


def test_retrieve_devuelve_payloads_no_objetos_de_qdrant(monkeypatch, fake_embed):
    monkeypatch.setattr(pipeline, "_search", lambda vector, limit: [_hit(0.9, section="Formación corporativa")])

    [chunk] = pipeline.retrieve("formación", min_score=0.5)

    assert isinstance(chunk, dict)
    assert chunk["section"] == "Formación corporativa"
    assert "score" not in chunk


def test_retrieve_embebe_la_consulta_y_pide_k_vecinos(monkeypatch, fake_embed):
    seen = {}

    def _search(vector, limit):
        seen.update(vector=vector, limit=limit)
        return []

    monkeypatch.setattr(pipeline, "_search", _search)
    pipeline.retrieve("¿Qué pasa si la terna no me convence?", k=4, min_score=0.5)

    assert fake_embed == ["¿Qué pasa si la terna no me convence?"]
    assert seen == {"vector": [0.1, 0.2, 0.3], "limit": 4}


# ---------------------------------------------------------------------------
# query() y generate_answer()
# ---------------------------------------------------------------------------

CHUNK = {
    "company": "nexova",
    "source_document": "pricing-model",
    "section": "Formación corporativa",
    "language": "es",
    "chunk_index": 2,
    "text": "Formación corporativa:\n- Programa de 8 semanas: desde 6.200 USD para grupos de hasta 15 personas.",
}


def test_query_devuelve_la_salida_del_modelo(monkeypatch):
    monkeypatch.setattr(pipeline, "retrieve", lambda q: [CHUNK])
    monkeypatch.setattr(pipeline, "_generate", lambda messages: "Respuesta del vendedor")

    assert pipeline.query("¿Cuánto cuesta un programa de 8 semanas?") == "Respuesta del vendedor"


def test_query_no_devuelve_el_texto_crudo_del_chunk(monkeypatch):
    seen = {}

    def _generate(messages):
        seen["messages"] = messages
        return "Nuestro programa de 8 semanas arranca en 6.200 USD."

    monkeypatch.setattr(pipeline, "retrieve", lambda q: [CHUNK])
    monkeypatch.setattr(pipeline, "_generate", _generate)

    answer = pipeline.query("¿Cuánto cuesta un programa de 8 semanas?")

    assert answer != CHUNK["text"]
    assert CHUNK["text"] not in answer
    # El chunk llegó al modelo como contexto, con su cabecera de trazabilidad
    user_message = seen["messages"][-1]["content"]
    assert "[pricing-model / Formación corporativa]" in user_message
    assert CHUNK["text"] in user_message


def test_query_sin_contexto_igual_pasa_por_el_modelo(monkeypatch):
    seen = {}

    def _generate(messages):
        seen["messages"] = messages
        return "La base de conocimiento no tiene información suficiente sobre eso."

    monkeypatch.setattr(pipeline, "retrieve", lambda q: [])
    monkeypatch.setattr(pipeline, "_generate", _generate)

    answer = pipeline.query("¿Tenéis oficina en Tokio?")

    assert "no tiene información suficiente" in answer
    assert pipeline.NO_CONTEXT_MARKER in seen["messages"][-1]["content"]


def test_query_es_retrieve_mas_generate_answer(monkeypatch):
    calls = []
    monkeypatch.setattr(pipeline, "retrieve", lambda q: calls.append(("retrieve", q)) or [CHUNK])

    def _generate_answer(question, context):
        calls.append(("generate_answer", question, len(context)))
        return "ok"

    monkeypatch.setattr(pipeline, "generate_answer", _generate_answer)
    pipeline.query("pregunta")

    assert calls == [("retrieve", "pregunta"), ("generate_answer", "pregunta", 1)]


def test_query_rechaza_pregunta_vacia(monkeypatch):
    monkeypatch.setattr(pipeline, "retrieve", lambda q: pytest.fail("no debe recuperar"))
    with pytest.raises(ValueError):
        pipeline.query("   ")


def test_prompt_de_sistema_aplica_restricciones_del_briefing():
    prompt = pipeline.SYSTEM_PROMPT
    assert "vendedor de Nexova" in prompt
    assert "Marcos Ibáñez" in prompt  # descuentos → aprobación humana
    assert "22%" in prompt
    assert "promedios" in prompt and "6 meses" in prompt
    assert "SOLO la información del CONTEXTO" in prompt


def test_modelos_de_embeddings_y_generacion_son_distintos():
    assert process.EMBEDDING_MODEL != pipeline.GENERATION_MODEL


# ---------------------------------------------------------------------------
# Chunking (setup sin Qdrant)
# ---------------------------------------------------------------------------


def test_cada_documento_produce_al_menos_3_chunks_con_metadatos():
    chunks = process.build_chunks()
    por_documento: dict[str, int] = {}
    for chunk in chunks:
        por_documento[chunk.source_document] = por_documento.get(chunk.source_document, 0) + 1
        payload = chunk.payload()
        assert payload["company"] == "nexova"
        assert payload["language"] == "es"
        assert payload["section"] and payload["text"]
    assert set(por_documento) == {"service-lines", "pricing-model", "hiring-process-sla", "objection-handling"}
    assert all(n >= 3 for n in por_documento.values())


def test_el_chunking_no_corta_reglas_por_la_mitad():
    chunks = {(c.source_document, c.section): c.text for c in process.build_chunks()}
    tiempos = chunks[("hiring-process-sla", "Tiempos de entrega comprometidos por tipo de búsqueda")]
    # La salvedad "son promedios, no garantía" viaja con los plazos que matiza
    assert "8 semanas promedio" in tiempos and "no una garantía contractual" in tiempos
    # Cada objeción va con su respuesta
    caro = chunks[("objection-handling", "22% me parece caro comparado con otras firmas.")]
    assert "Marcos Ibáñez" in caro
    # Las tres fases de pago del headhunting quedan juntas
    assert "30% al iniciar" in chunks[("pricing-model", "Headhunting ejecutivo")]
    assert "40% al momento" in chunks[("pricing-model", "Headhunting ejecutivo")]


def test_ids_deterministas_y_unicos():
    first = [process.point_id(c) for c in process.build_chunks()]
    second = [process.point_id(c) for c in process.build_chunks()]
    assert first == second
    assert len(set(first)) == len(first)


def test_setup_es_idempotente_con_qdrant_en_memoria(monkeypatch):
    from qdrant_client import QdrantClient

    client = QdrantClient(":memory:")
    monkeypatch.setattr(process, "get_qdrant_client", lambda: client)
    monkeypatch.setattr(process, "embed", lambda text: [float(len(text) % 7) + 1.0, 1.0, 0.5])

    n1 = process.setup()
    process.setup()
    process.setup(recreate=False)

    assert client.count(process.COLLECTION_NAME, exact=True).count == n1 == len(process.build_chunks())
