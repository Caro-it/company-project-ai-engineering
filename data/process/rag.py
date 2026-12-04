"""Preparación de datos e indexación de la base de conocimiento comercial de Nexova.

Hito 7 — RAG y Base de Conocimiento. Fuente de verdad: BRIEFING de Nexova del
módulo 07 (``docs/rag/rag-design.md`` resume las decisiones).

Responsabilidades de este módulo (una función por responsabilidad):

- ``load_documents()``  lee el corpus de ``docs/company-knowledge-base/``.
- ``chunk_document()``  divide un documento en unidades semánticas autocontenidas.
- ``embed()``           convierte un texto en vector con el modelo de EMBEDDINGS
                        (distinto del modelo de generación de ``data/pipelines/rag.py``).
- ``setup()``           (re)crea la colección ``nexova_knowledge`` en Qdrant e indexa
                        todos los chunks. Idempotente: IDs deterministas + upsert.

Uso (desde la raíz del monorepo):

    uv run --project services/api python -m data.process.rag
"""
from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Configuración
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]

# Variables en services/api/.env (donde ya viven las del resto de la API) o en un
# .env de la raíz. Las variables ya definidas en el entorno tienen prioridad.
load_dotenv(REPO_ROOT / "services" / "api" / ".env")
load_dotenv(REPO_ROOT / ".env")

KNOWLEDGE_BASE_DIR = REPO_ROOT / "docs" / "company-knowledge-base"

# Valores del BRIEFING (sección 2 y 3): no se cambian
COMPANY = "nexova"
COLLECTION_NAME = "nexova_knowledge"
LANGUAGE = "es"
# Archivo fuente → valor de `source_document` (enum del BRIEFING)
SOURCE_DOCUMENTS: dict[str, str] = {
    "nexova-service-lines.es.md": "service-lines",
    "nexova-pricing-model.es.md": "pricing-model",
    "nexova-hiring-process-sla.es.md": "hiring-process-sla",
    "nexova-objection-handling.es.md": "objection-handling",
}

# Gateway LLM de 4Geeks (compatible con la API de OpenAI)
LLM_BASE_URL = os.getenv("GEEKS_LLM_BASE_URL", "https://llm.4geeks.ai/v1")
# Modelo de EMBEDDINGS proporcionado por 4Geeks. Nunca el de generación.
EMBEDDING_MODEL = os.getenv(
    "RAG_EMBEDDING_MODEL", "madrid-spain/openrouter/perplexity/pplx-embed-v1-0.6b"
)

# Qdrant: servidor (docker compose → http://localhost:6333) o, si se define
# QDRANT_PATH, modo embebido en disco sin Docker (útil en local).
QDRANT_URL = os.getenv("QDRANT_URL", "http://localhost:6333")
QDRANT_PATH = os.getenv("QDRANT_PATH")
QDRANT_API_KEY = os.getenv("QDRANT_API_KEY")  # solo Qdrant Cloud

# Por debajo de este tamaño, un párrafo suelto sin estructura propia se agrupa en
# el chunk "Visión general" del documento (p. ej. la frase de introducción).
MIN_STANDALONE_CHARS = 120

# Espacio de nombres fijo para los IDs deterministas de los puntos
_ID_NAMESPACE = uuid.UUID("6f1c2a52-6a0e-4f4e-9b7a-0b6e5f3c1a77")


# ---------------------------------------------------------------------------
# Clientes (perezosos: importar el módulo no abre conexiones)
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def get_llm_client():
    """Cliente OpenAI apuntando al gateway de 4Geeks (embeddings y generación)."""
    from openai import OpenAI

    api_key = os.getenv("GEEKS_LLM_API_KEY")
    if not api_key:
        raise RuntimeError(
            "Falta GEEKS_LLM_API_KEY: añade tu key de 4Geeks (Perfil → Resources → "
            "LLM API Keys) a services/api/.env"
        )
    return OpenAI(api_key=api_key, base_url=LLM_BASE_URL)


@lru_cache(maxsize=1)
def get_qdrant_client():
    """Cliente de Qdrant: embebido si hay QDRANT_PATH, si no por URL."""
    from qdrant_client import QdrantClient

    if QDRANT_PATH:
        return QdrantClient(path=QDRANT_PATH)
    return QdrantClient(url=QDRANT_URL, api_key=QDRANT_API_KEY)


# ---------------------------------------------------------------------------
# Lectura y chunking
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Chunk:
    source_document: str
    title: str
    section: str
    chunk_index: int
    text: str

    def payload(self) -> dict:
        """Payload del BRIEFING (sección 3) que se guarda en Qdrant."""
        return {
            "company": COMPANY,
            "source_document": self.source_document,
            "section": self.section,
            "language": LANGUAGE,
            "chunk_index": self.chunk_index,
            "text": self.text,
        }

    def embedding_text(self) -> str:
        """Texto que se embebe: cabecera de contexto + cuerpo.

        La cabecera (título del documento y sección) ayuda a recuperar chunks
        cortos cuyo cuerpo no repite el tema, p. ej. un bloque de tarifas que
        empieza por "Tarifa estándar: 22%..." sin decir "headhunting".
        """
        return f"{self.title} — {self.section}\n\n{self.text}"


def load_documents(directory: Path = KNOWLEDGE_BASE_DIR) -> list[tuple[str, str]]:
    """Devuelve [(source_document, contenido)] de los documentos del BRIEFING."""
    documents = []
    for filename, source_document in SOURCE_DOCUMENTS.items():
        path = directory / filename
        if not path.exists():
            raise FileNotFoundError(
                f"Falta {path}. Cópialo desde 00-general-contexts/nexova/ del syllabus."
            )
        documents.append((source_document, path.read_text(encoding="utf-8")))
    return documents


_NUMBERED = re.compile(r"^\d+\.\s")
_BULLET = re.compile(r"^-\s")
_QUOTE = re.compile(r'^["“«]')
_REFERS_BACK = re.compile(r"^(Est[oae]s?|Dich[oa]s?)\b")


def _kind(block: str) -> str:
    first = block.splitlines()[0].strip()
    if _NUMBERED.match(first):
        return "numbered"
    if _BULLET.match(first):
        return "bullets"
    if _QUOTE.match(first):
        return "quote"
    if first.endswith(":"):
        return "labelled"  # "Etiqueta:" + lista en el mismo bloque, o una entradilla
    return "paragraph"


def _normalise(block: str) -> str:
    """Une las líneas cortadas a 80 columnas sin romper las viñetas."""
    lines: list[str] = []
    for raw in block.splitlines():
        line = raw.strip()
        if not line:
            continue
        starts_item = bool(
            _BULLET.match(line) or _NUMBERED.match(line) or line.startswith("Respuesta")
        )
        if lines and not starts_item and not lines[-1].endswith(":"):
            lines[-1] = f"{lines[-1]} {line}"
        else:
            lines.append(line)
    return "\n".join(lines)


def _section_for(kind: str, text: str) -> str:
    first = text.splitlines()[0].strip()
    if kind == "numbered":
        return _NUMBERED.sub("", first).split(":")[0].strip()
    if kind == "labelled":
        return first.rstrip(":").strip()
    if kind == "quote":
        quoted = re.match(r'^["“«](.+?)["”»]', first)
        return quoted.group(1).strip() if quoted else first
    # Párrafo: su primera cláusula, sin paréntesis y recortada
    clause = re.split(r"[.;,]\s", re.sub(r"\s*\(.*?\)", "", first))[0].rstrip(".;,")
    return clause if len(clause) <= 100 else clause[:97].rstrip() + "…"


def chunk_document(source_document: str, content: str) -> list[Chunk]:
    """Divide un documento en chunks semánticos autocontenidos.

    Reglas (en orden), pensadas para que ninguna condición quede cortada:

    1. Los bloques se separan por líneas en blanco; cada bloque es una unidad del
       documento (un servicio numerado, un bloque "Etiqueta:" con sus viñetas, una
       objeción con su respuesta, una regla en un párrafo).
    2. Una entradilla que termina en ":" seguida de una lista de viñetas se une a
       esa lista ("Tiempos de entrega comprometidos...:" + los tres perfiles).
    3. Un párrafo que remite al anterior ("Estos tiempos son promedios...") se
       une al bloque anterior: la salvedad viaja siempre con los datos que matiza.
    4. Los párrafos sueltos muy cortos (< MIN_STANDALONE_CHARS) se agrupan en un
       chunk "Visión general" al principio del documento.
    """
    lines = content.strip().splitlines()
    title = lines[0].lstrip("#").strip() if lines and lines[0].startswith("#") else source_document
    body = "\n".join(lines[1:] if lines and lines[0].startswith("#") else lines)

    blocks = [_normalise(b) for b in re.split(r"\n\s*\n", body) if b.strip()]

    units: list[tuple[str, str]] = []  # (kind, text)
    for block in blocks:
        kind = _kind(block)
        if units:
            prev_kind, prev_text = units[-1]
            is_lead_in = prev_kind == "labelled" and "\n" not in prev_text
            if is_lead_in and kind == "bullets":  # regla 2
                units[-1] = ("labelled", f"{prev_text}\n{block}")
                continue
            if kind == "paragraph" and _REFERS_BACK.match(block):  # regla 3
                units[-1] = (prev_kind, f"{prev_text}\n\n{block}")
                continue
        units.append((kind, block))

    overview: list[str] = []
    structured: list[tuple[str, str]] = []
    for kind, text in units:
        lead_in_alone = kind == "labelled" and "\n" not in text
        if (kind == "paragraph" or lead_in_alone) and len(text) < MIN_STANDALONE_CHARS:
            overview.append(text)  # regla 4
        else:
            structured.append((kind, text))

    chunks: list[Chunk] = []
    if overview:
        chunks.append(Chunk(source_document, title, "Visión general", 0, "\n\n".join(overview)))
    for kind, text in structured:
        chunks.append(
            Chunk(source_document, title, _section_for(kind, text), len(chunks), text)
        )
    return chunks


def build_chunks(directory: Path = KNOWLEDGE_BASE_DIR) -> list[Chunk]:
    """Chunks de todos los documentos del corpus, en orden."""
    chunks: list[Chunk] = []
    for source_document, content in load_documents(directory):
        chunks.extend(chunk_document(source_document, content))
    return chunks


def point_id(chunk: Chunk) -> str:
    """ID determinista (UUIDv5) → volver a ejecutar setup() actualiza, no duplica."""
    key = f"{COMPANY}:{chunk.source_document}:{chunk.chunk_index}:{chunk.section}"
    return str(uuid.uuid5(_ID_NAMESPACE, key))


# ---------------------------------------------------------------------------
# Embeddings
# ---------------------------------------------------------------------------


def embed(text: str) -> list[float]:
    """Vector de un texto con el modelo de embeddings de 4Geeks.

    La MISMA función se usa al indexar (chunks) y al consultar (pregunta), así
    ambos vectores viven en el mismo espacio. Solo se normalizan los espacios.
    """
    clean = " ".join(text.split())
    if not clean:
        raise ValueError("No se puede embeber un texto vacío")
    response = get_llm_client().embeddings.create(model=EMBEDDING_MODEL, input=clean)
    return list(response.data[0].embedding)


# ---------------------------------------------------------------------------
# Indexación
# ---------------------------------------------------------------------------


def setup(directory: Path = KNOWLEDGE_BASE_DIR, *, recreate: bool = True) -> int:
    """Indexa el corpus en la colección ``nexova_knowledge``. Devuelve el nº de chunks.

    Estrategia de idempotencia: limpiar y recargar. Con ``recreate=True`` (por
    defecto) la colección se borra y se vuelve a crear, así no quedan chunks
    huérfanos si un documento se acorta. Además los IDs son deterministas, de modo
    que con ``recreate=False`` un segundo upsert sobrescribe los mismos puntos.
    """
    from qdrant_client.models import Distance, PointStruct, VectorParams

    chunks = build_chunks(directory)
    vectors = [embed(chunk.embedding_text()) for chunk in chunks]
    dimension = len(vectors[0])

    client = get_qdrant_client()
    exists = client.collection_exists(COLLECTION_NAME)
    if exists and recreate:
        client.delete_collection(COLLECTION_NAME)
        exists = False
    if not exists:
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=VectorParams(size=dimension, distance=Distance.COSINE),
        )

    client.upsert(
        collection_name=COLLECTION_NAME,
        points=[
            PointStruct(id=point_id(chunk), vector=vector, payload=chunk.payload())
            for chunk, vector in zip(chunks, vectors, strict=True)
        ],
        wait=True,
    )
    return len(chunks)


def close_qdrant_client() -> None:
    """Cierra el cliente al acabar un script (evita el aviso de Qdrant al salir)."""
    cache_info = getattr(get_qdrant_client, "cache_info", None)
    if cache_info and cache_info().currsize:
        get_qdrant_client().close()
        get_qdrant_client.cache_clear()


def main() -> None:
    try:
        count = setup()
        client = get_qdrant_client()
        total = client.count(COLLECTION_NAME, exact=True).count
        dimension = client.get_collection(COLLECTION_NAME).config.params.vectors.size
        print(
            f"Colección '{COLLECTION_NAME}': {count} chunks indexados ({total} puntos en Qdrant), "
            f"vectores de {dimension} dimensiones, distancia coseno"
        )
        per_doc: dict[str, int] = {}
        for chunk in build_chunks():
            per_doc[chunk.source_document] = per_doc.get(chunk.source_document, 0) + 1
        for doc, n in per_doc.items():
            print(f"  - {doc}: {n} chunks")
    finally:
        close_qdrant_client()


if __name__ == "__main__":
    main()
