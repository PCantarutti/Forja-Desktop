import type { Task } from "../types";

/**
 * Lista de tarefas do turno, dentro do chat logo abaixo da última resposta (como a do Claude Desktop):
 * um cartão com um item por linha e o estado no ícone. Cada pedido tem a sua lista; a de um pedido
 * anterior só aparece, com o rótulo dela, enquanto o pedido novo ainda não criou a própria.
 */
export default function TodosBar({ tasks, antiga }: { tasks: Task[]; antiga?: boolean }) {
  if (!tasks.length) return null;
  return (
    <div className={`my-4 rounded-xl border border-line px-4 py-3 ${antiga ? "opacity-70" : ""}`}>
      {antiga && <div className="mb-2 text-xs text-muted">Plano de antes da sua última mensagem</div>}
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
