// Convites do serviço de túnel, um por pessoa (chave `convite:<codigo>` no KV REGISTROS do Worker).
//   npm run convite -- criar <codigo> "<nome>"   cria (código: 4 a 40 letras, números ou hífen; sem maiúsculas)
//   npm run convite -- listar                    códigos, de quem são e quantas instalações cada um registrou
//   npm run convite -- revogar <codigo>          apaga: a pessoa não registra instalação nova nem renova a dela
// Usa o wrangler deste pacote, logado na conta (npx wrangler login).
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const WRANGLER = fileURLToPath(new URL("../node_modules/wrangler/bin/wrangler.js", import.meta.url));
const kv = (...args) => {
  const r = spawnSync(process.execPath, [WRANGLER, "kv", "key", ...args, "--binding", "REGISTROS", "--remote"],
                      { encoding: "utf8", cwd: fileURLToPath(new URL("..", import.meta.url)) });
  if (r.status) throw new Error((r.stderr || r.stdout).trim());
  return r.stdout.trim();
};
const lista = (prefixo) => JSON.parse(kv("list", "--prefix", prefixo).replace(/^[^[]*/s, "")).map((k) => k.name);
const valor = (chave) => JSON.parse(kv("get", chave).split("\n").filter((l) => l.startsWith("{")).pop() || "{}");

const [acao, codigo, ...nome] = process.argv.slice(2);
if (acao === "criar") {
  if (!/^[a-z0-9-]{4,40}$/.test(codigo || "")) throw new Error("código: 4 a 40 letras minúsculas, números ou hífen");
  kv("put", `convite:${codigo}`, JSON.stringify({ nome: nome.join(" ") || codigo, criado: new Date().toISOString() }));
  console.log(`convite "${codigo}" criado`);
} else if (acao === "revogar") {
  kv("delete", `convite:${codigo}`);
  console.log(`convite "${codigo}" revogado (o túnel que já roda segue até ser removido; ver README)`);
} else if (acao === "listar") {
  const usos = {};
  for (const id of lista("id:")) {
    const c = valor(id).convite || "(sem convite)";
    usos[c] = (usos[c] || 0) + 1;
  }
  for (const chave of lista("convite:")) {
    const c = chave.slice("convite:".length);
    console.log(`${c}\t${valor(chave).nome}\t${usos[c] || 0} instalação(ões)`);
  }
  if (usos["(sem convite)"]) console.log(`(sem convite)\t\t${usos["(sem convite)"]} instalação(ões) de antes dos convites`);
} else {
  console.log("uso: npm run convite -- criar <codigo> \"<nome>\" | listar | revogar <codigo>");
}
