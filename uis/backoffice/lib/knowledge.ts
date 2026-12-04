// Cliente del asistente comercial (Hito 7 — RAG): POST /knowledge/query de services/api.
// La API solo devuelve { answer }: el texto generado por el modelo, nunca chunks ni scores.
import { API_URL, apiFetch, failedRequestStatus, statusErrorMessage } from "@/lib/api";
import { ApiError } from "@/lib/account";

// Recuperar + generar con el LLM puede tardar más que una petición normal
export const KNOWLEDGE_TIMEOUT_MS = 60_000;

export const QUESTION_MIN = 3;
export const QUESTION_MAX = 1000;

interface KnowledgeAnswer {
  answer: string;
}

function knowledgeErrorMessage(status: number): string {
  if (status === 503) {
    return "El asistente comercial no está disponible ahora mismo. Inténtalo de nuevo en unos minutos.";
  }
  if (status === 422) {
    return `Escribe una pregunta de entre ${QUESTION_MIN} y ${QUESTION_MAX} caracteres.`;
  }
  return statusErrorMessage(status);
}

export async function askKnowledgeBase(question: string): Promise<string> {
  let res: Response;
  try {
    res = await apiFetch(
      "/knowledge/query",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question }),
      },
      API_URL,
      KNOWLEDGE_TIMEOUT_MS,
    );
  } catch (e) {
    const status = failedRequestStatus(e);
    throw new ApiError(statusErrorMessage(status), status);
  }
  if (!res.ok) throw new ApiError(knowledgeErrorMessage(res.status), res.status);

  let data: KnowledgeAnswer;
  try {
    data = (await res.json()) as KnowledgeAnswer;
  } catch {
    throw new ApiError("Respuesta inesperada del servidor. Inténtalo de nuevo.", res.status);
  }
  if (typeof data.answer !== "string" || !data.answer.trim()) {
    // Una respuesta vacía nunca se muestra como si fuera una respuesta válida
    throw new ApiError("El asistente no ha devuelto ninguna respuesta. Inténtalo de nuevo.", res.status);
  }
  return data.answer;
}
