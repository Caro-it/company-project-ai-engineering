import { KnowledgeAssistant } from "@/components/KnowledgeAssistant";
import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Asistente comercial — Nexova Solutions",
};

export default function ConocimientoPage() {
  return (
    <div className="mx-auto max-w-4xl">
      <h1 className="text-2xl font-bold tracking-tight text-[#001D4A]">
        Asistente comercial
      </h1>
      <p className="mt-2 max-w-3xl text-slate-600">
        Para SDRs y account managers: pregunta antes o durante una llamada qué
        incluye cada línea de servicio, cómo funcionan las tarifas, cuánto tarda
        una búsqueda o cómo responder a una objeción.
      </p>
      <div className="mt-6">
        <KnowledgeAssistant />
      </div>
    </div>
  );
}
