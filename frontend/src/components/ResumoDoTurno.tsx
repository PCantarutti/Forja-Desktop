import { useEffect, useState } from "react";
import { api } from "../api";
import Confirma from "./Confirma";

type Arquivo = { path: string; status: string; additions: number; deletions: number };

/**
 * Resumo do fim do turno, como no Claude Desktop: os arquivos que a ÚLTIMA resposta alterou, com +/- por
 * arquivo, Desfazer e Ver alterações. Só aparece com a conversa parada; um prompt novo o tira da tela.
 */
export default function ResumoDoTurno(props: {
  convId: number;
  turnId: number;
  refreshKey: number;
  onDesfazer: () => void;
  onVer: () => void;
}) {
  const [arquivos, setArquivos] = useState<Arquivo[]>([]);
  useEffect(() => {
    let vivo = true;
    api.get<{ files: Arquivo[]; turn_id?: number | null }>(`/conversations/${props.convId}/changes?turn_id=${props.turnId}`)
      // backend antigo não recorta por turno (e não devolve turn_id): sem ele, nada de resumo errado
      .then((r) => vivo && setArquivos(r.turn_id === props.turnId ? r.files.filter((f) => f.status !== "unchanged") : []))
      .catch(() => vivo && setArquivos([]));
    return () => { vivo = false; };
  }, [props.convId, props.turnId, props.refreshKey]);
  if (!arquivos.length) return null;
  const mais = arquivos.reduce((n, f) => n + f.additions, 0);
  const menos = arquivos.reduce((n, f) => n + f.deletions, 0);
  const nome = (p: string) => p.split(/[\\/]/).pop() || p;
  return (
    <div className="my-4 overflow-hidden rounded-xl border border-line text-[14px]">
      <div className="flex items-center justify-between border-b border-line px-4 py-2.5">
        <span className="text-fg">
          {arquivos.length === 1 ? "Editou 1 arquivo" : `Editou ${arquivos.length} arquivos`}
        </span>
        <Confirma
          rotulo="Desfazer"
          pergunta="Desfazer as alterações desta resposta? Comandos (run_command) não voltam"
          titulo={arquivos.map((f) => f.path).join("\n")}
          onSim={props.onDesfazer}
          className="text-muted hover:text-fg"
        />
      </div>
      <ul className="px-2 py-1.5">
        {arquivos.map((f) => (
          <li key={f.path}>
            <button onClick={props.onVer} title={f.path}
                    className="flex w-full items-center gap-3 rounded-lg px-2 py-1.5 text-left hover:bg-raised/60">
              <span className="shrink-0 font-mono text-xs text-faint">&lt;&gt;</span>
              <span className="min-w-0 flex-1 truncate text-fg-2">{nome(f.path)}</span>
              {f.status === "created" && <span className="text-xs text-faint">novo</span>}
              {f.status === "deleted" && <span className="text-xs text-faint">apagado</span>}
              <span className="shrink-0 font-mono text-[13px]">
                <span className="text-emerald-400">+{f.additions}</span>{" "}
                <span className="text-red-400">−{f.deletions}</span>
              </span>
            </button>
          </li>
        ))}
      </ul>
      <button onClick={props.onVer} className="flex items-center gap-2 px-4 pt-0.5 pb-3 text-left text-fg-2 hover:text-fg">
        Ver alterações
        <span className="font-mono text-[13px]">
          <span className="text-emerald-400">+{mais}</span> <span className="text-red-400">−{menos}</span>
        </span>
      </button>
    </div>
  );
}
