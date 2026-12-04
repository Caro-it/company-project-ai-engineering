// lib/knowledge.ts: cliente del asistente comercial (POST /knowledge/query).
import { askKnowledgeBase } from "@/lib/knowledge";

function mockFetch(response: Partial<Response> | Error) {
  global.fetch = jest.fn(() =>
    response instanceof Error ? Promise.reject(response) : Promise.resolve(response as Response),
  ) as jest.Mock;
}

function jsonResponse(status: number, body: unknown): Partial<Response> {
  return { ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body) };
}

describe("askKnowledgeBase", () => {
  test("devuelve el answer generado y envía la pregunta por POST", async () => {
    mockFetch(jsonResponse(200, { answer: "Desde 6.200 USD." }));
    await expect(askKnowledgeBase("¿Cuánto cuesta 8 semanas?")).resolves.toBe("Desde 6.200 USD.");
    const [url, init] = (global.fetch as jest.Mock).mock.calls[0];
    expect(url).toMatch(/\/knowledge\/query$/);
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ question: "¿Cuánto cuesta 8 semanas?" });
  });

  test("un 503 da un mensaje propio del asistente", async () => {
    mockFetch(jsonResponse(503, { detail: "x" }));
    await expect(askKnowledgeBase("hola hola")).rejects.toThrow(/asistente comercial no está disponible/);
  });

  test("una respuesta vacía es un error, no una respuesta en blanco", async () => {
    mockFetch(jsonResponse(200, { answer: "  " }));
    await expect(askKnowledgeBase("hola hola")).rejects.toThrow(/no ha devuelto ninguna respuesta/);
  });

  test("un fallo de red se traduce a texto fijo", async () => {
    mockFetch(new TypeError("Failed to fetch"));
    await expect(askKnowledgeBase("hola hola")).rejects.toThrow(/conectar con el servidor/);
  });
});
