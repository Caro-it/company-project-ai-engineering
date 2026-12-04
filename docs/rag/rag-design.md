# Diseño RAG — Base de conocimiento comercial de Nexova

Hito 7 — RAG y Base de Conocimiento. Fuente de verdad: BRIEFING de Nexova del módulo 07 (`07-trainning-rag/nexova-BRIEFING.es.md` del syllabus).

**Para quién:** los 18 account managers y SDRs de Marcos Ibáñez (Director de Ventas). Lo usan antes o durante una llamada con un prospecto para responder qué incluye cada línea de servicio, cuánto cuesta, cuánto tarda una búsqueda o cómo contestar una objeción, sin escalar a un account manager senior.

**Qué devuelve:** siempre un texto redactado por el modelo de generación, con la voz de un vendedor de Nexova y una línea `Fuente:` que permite trazar la respuesta al documento y la sección. Nunca devuelve el resultado crudo de Qdrant.

## 1. Proceso RAG de extremo a extremo

```mermaid
flowchart LR
  SRC["00-general-contexts/nexova/*.es.md"] -->|copia| KB["docs/company-knowledge-base/"]
  KB --> SETUP["setup()"]
  SETUP --> CH["chunk_document()"]
  CH --> E1["embed() · modelo de embeddings"]
  E1 --> QD[("Qdrant · nexova_knowledge")]
  UI["Backoffice /conocimiento"] -->|"POST {question}"| API["POST /knowledge/query"]
  API --> Q["query()"]
  Q --> R["retrieve()"]
  R --> E2["embed(pregunta)"]
  E2 --> QD
  QD -->|"payloads ≥ min_score"| R
  R --> G["generate_answer() · modelo de chat"]
  G -->|"{answer}"| API --> UI
```

1. **Corpus.** Los cuatro documentos del BRIEFING se copiaron tal cual desde `00-general-contexts/nexova/` a `docs/company-knowledge-base/`: `nexova-service-lines.es.md`, `nexova-pricing-model.es.md`, `nexova-hiring-process-sla.es.md` y `nexova-objection-handling.es.md`.
2. **Indexación — `setup()`** (`data/process/rag.py`): lee los cuatro archivos (`load_documents()`), los trocea (`chunk_document()`), embebe cada chunk con `embed()` y hace upsert en la colección `nexova_knowledge`. Se ejecuta con `uv run --project services/api python -m data.process.rag`.
3. **Consulta — `retrieve()`** (`data/pipelines/rag.py`): embebe la pregunta con la **misma** `embed()`, pide a Qdrant los `k = 5` vecinos más cercanos y descarta los que quedan por debajo de `min_score`. Devuelve una lista de payloads (diccionarios), que puede ser corta o vacía.
4. **Generación — `generate_answer(question, context)`**: arma el prompt (prompt de sistema con la voz y las restricciones del BRIEFING + contexto con cabeceras `[source_document / section]` + pregunta) y llama al modelo de chat. Si no hay contexto, el modelo recibe la marca `sin contexto` y debe responder que no hay información suficiente.
5. **`query(question)`** = `retrieve()` + `generate_answer()`. Es la única función que llaman la API y la UI. El agente LangGraph del siguiente hito podrá usar `retrieve()` y `generate_answer()` como dos nodos separados.
6. **API — `POST /knowledge/query`** (`services/api/app/routers/knowledge.py`): valida `{question}`, llama a `query()` y responde `{answer}`. Requiere sesión (es una herramienta interna). Si Qdrant o el gateway fallan, 503 con un mensaje genérico; el detalle queda en el log del servidor.
7. **UI — `/conocimiento`** en el backoffice (`components/KnowledgeAssistant.tsx`): textarea, botón, preguntas frecuentes de un clic, y estados de carga, error y respuesta diferenciados. Una respuesta vacía se trata como error, nunca como respuesta en blanco.

### Restricciones de negocio en el prompt

El prompt de sistema (`SYSTEM_PROMPT` en `data/pipelines/rag.py`) traslada las secciones 4 y 6 del BRIEFING:

| Restricción del BRIEFING | Regla en el prompt |
|---|---|
| Voz de vendedor de Nexova, seguro y orientado a cerrar | Frases que el SDR pueda decirle tal cual al prospecto |
| Faithfulness: ningún %, importe o plazo puede diferir | Copiar exactamente las cifras del contexto |
| Nunca ofrecer descuento sobre el 22% | Cualquier descuento o condición especial requiere aprobación de Marcos Ibáñez |
| Tiempos como promedios, no garantías (salvo el reemplazo de 6 meses) | Regla 4 del prompt |
| Transparencia sobre competidores | Regla 5, con la política de `objection-handling` |
| Sin contexto → decirlo, nunca inventar | Regla 6 + marca `sin contexto` cuando `retrieve()` vuelve vacía |
| Respuesta trazable a la fuente | Línea final `Fuente: documento / sección` |

Además se usa `temperature = 0.2` para que el modelo no se aparte de las cifras.

## 2. Estrategia de chunking

**Estrategia: por bloques semánticos del documento (híbrida, guiada por la estructura), sin tamaño fijo.** Los documentos son cortos (≈ 900–1.300 caracteres cada uno) y ya están organizados en unidades autocontenidas: un servicio numerado, un bloque de tarifas por línea de servicio, una regla del SLA o una objeción con su respuesta. Un corte por tamaño fijo partiría justo esas unidades (por ejemplo, separaría "30% al iniciar" de "40% al momento de la contratación", o una objeción de su respuesta).

Reglas de `chunk_document()`, en orden:

1. Los bloques se separan por líneas en blanco. Las líneas cortadas a 80 columnas se unen, pero las viñetas y la línea "Respuesta…" conservan su salto.
2. Una entradilla que termina en `:` seguida de una lista se une a esa lista ("Tiempos de entrega comprometidos por tipo de búsqueda:" + los tres perfiles).
3. Un párrafo que remite al anterior ("Estos tiempos son promedios…") se une al bloque anterior: **la salvedad viaja siempre con los datos que matiza**, así el modelo nunca ve los plazos sin la aclaración de que no son una garantía.
4. Los párrafos sueltos de menos de 120 caracteres (la frase de introducción y la de cierre de `service-lines`) se agrupan en un chunk "Visión general".

`section` se deriva del propio bloque: el nombre del servicio numerado, la etiqueta antes de `:`, el texto de la objeción entre comillas o la primera cláusula del párrafo.

**Resultado: 14 chunks** (todos los documentos producen ≥ 3, como exige el BRIEFING):

| `source_document` | Chunks | Secciones |
|---|---|---|
| `service-lines` | 4 | Visión general · Headhunting ejecutivo y de mandos medios · Outsourcing de equipos de soporte al cliente · Formación corporativa en habilidades blandas y liderazgo |
| `pricing-model` | 3 | Headhunting ejecutivo · Outsourcing de soporte al cliente · Formación corporativa |
| `hiring-process-sla` | 3 | Tiempos de entrega por tipo de búsqueda (con la salvedad de promedios) · Escalado a las 4 semanas · Sin garantía con ubicación muy restrictiva |
| `objection-handling` | 4 | Una por objeción, cada una con su respuesta |

Tamaño: entre 144 y 455 caracteres por chunk (≈ 40–120 tokens). Cada chunk se puede leer solo y contiene completa la regla o condición que expresa.

**Texto que se embebe:** `"{título del documento} — {sección}\n\n{cuerpo}"`. La cabecera da contexto a chunks cuyo cuerpo no nombra el tema (el bloque de tarifas empieza por "Tarifa estándar: 22%…" sin decir de qué servicio). En el payload, `text` guarda solo el cuerpo, que es lo que va al prompt.

**Payload de cada punto** (BRIEFING, sección 3): `company = "nexova"`, `source_document` (enum del BRIEFING), `section`, `language = "es"`, `chunk_index` y `text`.

**Idempotencia:** limpiar y recargar. `setup()` borra y recrea la colección en cada ejecución (así no quedan chunks huérfanos si un documento se acorta). Además los IDs son deterministas (UUIDv5 de `nexova:source_document:chunk_index:section`), de modo que con `setup(recreate=False)` un segundo upsert sobrescribe los mismos puntos. Lo comprueba `test_setup_es_idempotente_con_qdrant_en_memoria`.

## 3. Prácticas de embeddings

| | Valor |
|---|---|
| Gateway | `https://llm.4geeks.ai/v1` (compatible con OpenAI), key de estudiante de 4Geeks en `GEEKS_LLM_API_KEY` |
| Modelo de **embeddings** | `madrid-spain/openrouter/perplexity/pplx-embed-v1-0.6b` (`RAG_EMBEDDING_MODEL`), el modelo de embeddings que ofrece la key de 4Geeks |
| Modelo de **generación** | `madrid-spain/openrouter/deepseek/deepseek-v4-flash` (`RAG_GENERATION_MODEL`), modelo de chat de la key de 4Geeks |
| Dimensión del vector | 1024 (se lee del primer vector al crear la colección, así no hay desajuste) |
| Distancia en Qdrant | Coseno (`Distance.COSINE`) |
| `k` | 5 |
| `min_score` | **0,35** (`RAG_MIN_SCORE`) |

Son dos IDs de modelo distintos y un test lo comprueba (`test_modelos_de_embeddings_y_generacion_son_distintos`). Ambos se configuran por variable de entorno, así se puede cambiar cualquiera sin tocar el código.

**Uso consistente de `embed()`:** una sola función en `data/process/rag.py`, importada por `data/pipelines/rag.py`. La usan `setup()` para los chunks y `retrieve()` para la pregunta, con el mismo modelo y el mismo preprocesado. Por eso los dos vectores viven en el mismo espacio.

**Preprocesado:** solo se colapsan los espacios y saltos de línea (`" ".join(text.split())`). No se pasa a minúsculas ni se quitan tildes, signos ni cifras: los porcentajes e importes ("22%", "6.200 USD") son justo lo que el SDR pregunta. No se normaliza el vector a mano: la distancia coseno ya es independiente de la norma.

### Umbral `min_score` y cómo se afinó

`data/eval/recall_at_3.py` lanza las preguntas de `data/eval/test-queries.json` contra la colección real:

- 13 preguntas del dominio (las 4 fuentes cubiertas, con 4 objeciones reales de `objection-handling`), cada una con su chunk esperado.
- 4 preguntas fuera del dominio (tiempo, receta, fútbol, VPN), sin chunk esperado.

Para cada umbral entre 0,20 y 0,90 mide qué % de preguntas del dominio conserva su chunk correcto en el top 3 y qué % de preguntas fuera del dominio se queda sin contexto. Se eligió el umbral que separa las dos poblaciones sin perder Recall@3.

Resultado (ejecución del 4 dic 2026, `data/eval/rag-eval-results.json`):

| | Score coseno |
|---|---|
| Chunk correcto de las preguntas del dominio | entre **0,49** (q03, formato virtual o híbrido) y **0,71** (q10, objeción del 22%) |
| Mejor chunk de las preguntas fuera del dominio | entre 0,04 y **0,14** |

| `min_score` | Recall@3 con umbral | Fuera de dominio sin contexto |
|---|---|---|
| 0,20 – 0,45 | 100% | 100% |
| 0,50 | 92% | 100% |
| 0,55 | 77% | 100% |
| 0,60 | 69% | 100% |
| 0,70 | 8% | 100% |

Cualquier valor entre 0,15 y 0,49 separa las dos poblaciones. Se eligió **0,35**: deja unos 0,14 de margen por debajo de la pregunta del dominio con peor score y 0,21 por encima de la mejor pregunta fuera del dominio. Además, descarta los chunks de relleno que aparecen en 2.ª y 3.ª posición con scores de 0,20–0,33, así el prompt solo lleva contexto relevante. Con 0,50 o más ya se perderían preguntas buenas (formato de la formación, plazos de un director).

## 4. Evaluación de la recuperación (Recall@3)

Recall@3 = preguntas del dominio con el chunk esperado (`source_document` + `section`) entre los 3 primeros resultados / total de preguntas del dominio. Objetivo del BRIEFING: **≥ 80%**.

**Resultado: Recall@3 = 100% (13/13)**, por encima del 80% del BRIEFING. Las 13 preguntas del dominio tienen su chunk esperado en **1.ª posición**. Cubren los 4 documentos fuente: 3 de `service-lines`, 3 de `pricing-model`, 3 de `hiring-process-sla` y 4 de `objection-handling`.

### Respuestas de ejemplo (de extremo a extremo)

Con `python -m data.pipelines.rag` se guardan en [`data/eval/rag-sample-answers.md`](../../data/eval/rag-sample-answers.md). Revisadas contra los documentos fuente:

- **Formación de 8 semanas:** "desde 6.200 USD para grupos de hasta 15 personas", y más de 15 personas requieren cotización personalizada. Cifras exactas.
- **La terna no convence:** ronda adicional sin costo con feedback específico, como dice `objection-handling`.
- **Bajar del 22% al 15%:** no ofrece descuento, remite a la aprobación de Marcos Ibáñez y defiende el valor (garantía de 6 meses y verificación de referencias).
- **Plazo de un director comercial:** 6 semanas **promedio**, terna de 3 a 4, y aclara que no es una garantía contractual. La única garantía es el reemplazo de 6 meses.
- **¿Oficina en Tokio?:** ningún chunk supera el umbral, así que el modelo responde que la base de conocimiento no lo confirma y remite a un account manager senior (`Fuente: ninguna`).

Observación: en la respuesta de Tokio el modelo menciona las oficinas de Valencia y Miami, que no vienen del contexto sino del prompt de sistema. Ese dato es correcto según `CONTEXT.md`, pero si se quisiera una política más estricta habría que quitarlo del prompt.

Resultados completos (top 3 con scores por pregunta y barrido de umbrales): [`data/eval/rag-eval-results.json`](../../data/eval/rag-eval-results.json).

## 5. Cómo ejecutarlo

Desde la raíz del monorepo, con la key en `services/api/.env` (ver `services/api/.env.example`):

```powershell
docker compose up -d qdrant                                        # Qdrant en localhost:6333
uv run --project services/api python -m data.process.rag           # setup(): indexa los 14 chunks
uv run --project services/api python -m data.eval.recall_at_3      # Recall@3 + barrido de umbrales
uv run --project services/api python -m pytest tests/pipelines/test_rag.py
cd services/api; uv run uvicorn app.main:app --reload --port 8000  # API
npm --prefix uis/backoffice run dev                                # UI en http://localhost:3001/conocimiento
```

Sin Docker: define `QDRANT_PATH=../../data/qdrant-local` (o una ruta absoluta) en `services/api/.env` y Qdrant corre embebido en disco. En ese modo solo un proceso puede abrir la carpeta a la vez: ejecuta `setup()` con la API parada.

## 6. Pruebas

- `tests/pipelines/test_rag.py` (16 tests, sin Qdrant en vivo ni LLM): `retrieve()` filtra por `min_score`, puede devolver menos de `k` o nada, y devuelve payloads; `query()` devuelve la salida del modelo y no el texto crudo, pasa por el modelo también sin contexto y compone `retrieve()` + `generate_answer()`; el prompt lleva las restricciones del BRIEFING; los modelos son distintos; el chunking no corta reglas, da ≥ 3 chunks por documento e IDs deterministas; y `setup()` es idempotente contra un Qdrant en memoria.
- `services/api/tests/test_knowledge_api.py` (4 tests): la respuesta es solo `{answer}`, exige token, valida la pregunta y un fallo del pipeline da 503 sin detalles internos.
- `uis/backoffice/__tests__/knowledge.test.ts` (4 tests): cliente de la UI, mensaje propio para el 503 y respuesta vacía tratada como error.

## 7. Limitaciones conocidas

- El backoffice no tiene modo oscuro; la página sigue su diseño actual (solo claro).
- En Docker, el servicio `api` del compose de #infra-40 se construye solo con `./services`: cuando se integren, hará falta montar `data/` y `docs/company-knowledge-base/` en el contenedor y usar `QDRANT_URL=http://qdrant:6333`.
- El corpus solo está en español (`language = "es"`); las versiones `.en.md` no se indexan.
