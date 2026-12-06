import { useState } from "react";
import type { Task } from "../types";
import { ChevronDown } from "./icons";

/**
 * Lista de tarefas do pedido atual, dentro do chat logo abaixo da última resposta (como a do Claude Desktop):
 * um item por linha, o estado no ícone. Durante o turno fica aberta; terminado o turno, `recolhivel` a fecha
 * numa linha com o resumo, que abre de novo no clique. Um prompt novo a tira da tela (App.planoDoChat).
 */
export default function TodosBar({ tasks, recolhivel }: { tasks: Task[]; recolhivel?: boolean }) {
  const [aberta, setAberta] = useState(false);
  if (!tasks.length) return null;
  const feitas = tasks.filter((t) => t.status === "done").length;
  const lista = (
    <ul className="space-y-2">
      {tasks.map((t, i) => (
        <li key={i} className="flex items-start gap-2.5 text-[14px] leading-snug">
          <Icone status={t.status} />
          <span className={t.status === "doing" ? "text-fg" : t.status === "done" ? "text-muted line-through decoration-muted/40" : "text-muted"}>
            {t.text}
          </span>
        </li>
      ))}
    </ul>
  );
  if (!recolhivel) return <div className="my-4 rounded-xl border border-line px-4 py-3">{lista}</div>;
  return (
    <div className="my-4 rounded-xl border border-line">
      <button onClick={() => setAberta((v) => !v)} aria-expanded={aberta}
              className="flex w-full items-center gap-2.5 px-4 py-2.5 text-left text-[14px] text-fg-2 hover:text-fg">
        <Icone status={feitas === tasks.length ? "done" : "pending"} />
        <span>Tarefas</span>
        <span className="text-muted">{feitas}/{tasks.length} concluída{tasks.length === 1 ? "" : "s"}</span>
        <ChevronDown className={`ml-auto size-4 shrink-0 text-faint transition-transform ${aberta ? "rotate-180" : ""}`} />
      </button>
      {aberta && <div className="border-t border-line px-4 py-3">{lista}</div>}
    </div>
  );
}

function Icone({ status }: { status: Task["status"] }) {
  const base = "mt-[2px] size-4 shrink-0";
  if (status === "done")
    return (
      <svg viewBox="0 0 16 16" className={`${base} text-emerald-400`} aria-label="concluída">
        <circle cx="8" cy="8" r="7" fill="currentColor" opacity=".18" />
        <circle cx="8" cy="8" r="7" fill="none" stroke="currentColor" strokeWidth="1.3" />
        <path d="M5 8.2l2 2 4-4.4" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    );
  if (status === "doing")
    return (
      <svg viewBox="0 0 16 16" className={`${base} text-fg`} aria-label="em andamento">
        <circle cx="8" cy="8" r="7" fill="none" stroke="currentColor" strokeWidth="1.3" />
        {[5, 8, 11].map((x) => <circle key={x} cx={x} cy="8" r="1" fill="currentColor" />)}
      </svg>
    );
  return (
    <svg viewBox="0 0 16 16" className={`${base} text-faint`} aria-label="pendente">
      <circle cx="8" cy="8" r="7" fill="none" stroke="currentColor" strokeWidth="1.3" strokeDasharray="2.2 2.2" />
    </svg>
  );
}
