"use client";

import { useState, type FormEvent } from "react";

import { errorMessage } from "@/lib/account";
import { askKnowledgeBase, QUESTION_MAX, QUESTION_MIN } from "@/lib/knowledge";

// Preguntas típicas de un prospecto (BRIEFING Hito 7, sección 7 y objeciones)
const EXAMPLES = [
  "¿Cuánto cuesta un programa de formación de 8 semanas?",
  "¿Qué pasa si la terna no me convence?",
  "El prospecto dice que el 22% le parece caro, ¿qué le respondo?",
  "¿Cuánto se tarda en cubrir un puesto de director?",
];

type Status = "idle" | "loading" | "success" | "error";

export function KnowledgeAssistant() {
  const [question, setQuestion] = useState("");
  const [asked, setAsked] = useState("");
  const [answer, setAnswer] = useState("");
  const [error, setError] = useState("");
  const [status, setStatus] = useState<Status>("idle");
  const loading = status === "loading";

  async function ask(text: string) {
    const clean = text.trim();
    if (clean.length < QUESTION_MIN) {
      setError(`Escribe una pregunta de al menos ${QUESTION_MIN} caracteres.`);
      setStatus("error");
      return;
    }
    setStatus("loading");
    setError("");
    setAnswer("");
    setAsked(clean);
    try {
      setAnswer(await askKnowledgeBase(clean));
      setStatus("success");
    } catch (e) {
      setError(errorMessage(e));
      setStatus("error");
    }
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void ask(question);
  }

  return (
    <div className="space-y-6">
      <form
        onSubmit={onSubmit}
        className="rounded-lg border border-slate-200 bg-white p-5 shadow-sm"
        aria-describedby="knowledge-help"
      >
        <label htmlFor="knowledge-question" className="block font-semibold text-[#001D4A]">
          Pregunta del prospecto
        </label>
        <p id="knowledge-help" className="mt-1 text-sm text-slate-600">
          Responde con lo que dicen los documentos comerciales de Nexova (líneas de
          servicio, tarifas, SLA y objeciones). Si algo no está documentado, te lo dirá.
        </p>
        <textarea
          id="knowledge-question"
          name="question"
          rows={3}
          maxLength={QUESTION_MAX}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
              e.preventDefault();
              void ask(question);
            }
          }}
          disabled={loading}
          placeholder="Ej.: ¿Cuánto cuesta un programa de formación de 8 semanas?"
          className="mt-3 w-full rounded-md border border-slate-300 px-3 py-2 text-slate-900 focus:border-[#001D4A] focus:ring-2 focus:ring-[#ECA400] focus:outline-none disabled:bg-slate-100"
        />
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button
            type="submit"
            disabled={loading || question.trim().length === 0}
            className="rounded-md bg-[#001D4A] px-4 py-2 font-semibold text-white hover:bg-[#0a2d66] focus:ring-2 focus:ring-[#ECA400] focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
          >
            {loading ? "Consultando…" : "Preguntar"}
          </button>
          <span className="text-xs text-slate-500">Ctrl + Enter para enviar</span>
        </div>

        <div className="mt-4">
          <p className="text-sm font-medium text-slate-700">Preguntas frecuentes:</p>
          <ul className="mt-2 flex flex-wrap gap-2">
            {EXAMPLES.map((example) => (
              <li key={example}>
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => {
                    setQuestion(example);
                    void ask(example);
                  }}
                  className="rounded-full border border-slate-300 px-3 py-1 text-sm text-slate-700 hover:border-[#001D4A] hover:text-[#001D4A] focus:ring-2 focus:ring-[#ECA400] focus:outline-none disabled:opacity-60"
                >
                  {example}
                </button>
              </li>
            ))}
          </ul>
        </div>
      </form>

      <section aria-live="polite" aria-busy={loading}>
        {loading && (
          <p className="rounded-lg border border-slate-200 bg-slate-50 p-5 text-slate-700" role="status">
            Buscando en la base de conocimiento y redactando la respuesta…
          </p>
        )}

        {status === "error" && (
          <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-5 text-red-800">
            {error}
          </p>
        )}

        {status === "success" && (
          <article className="rounded-lg border border-slate-200 bg-white p-5 shadow-sm">
            <h2 className="text-sm font-semibold tracking-wide text-slate-500 uppercase">
              Respuesta
            </h2>
            <p className="mt-1 text-sm text-slate-600">
              <span className="font-medium">Pregunta:</span> {asked}
            </p>
            <div className="mt-3 whitespace-pre-line text-slate-900">{answer}</div>
            <p className="mt-4 text-xs text-slate-500">
              Generada por IA a partir de los documentos comerciales. Descuentos y
              condiciones especiales siempre requieren aprobación de Marcos Ibáñez.
            </p>
          </article>
        )}
      </section>
    </div>
  );
}
