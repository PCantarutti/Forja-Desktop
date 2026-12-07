// Teste do Worker sem Cloudflare: API e KV em memória. `node teste.mjs` (Node 20+).
import assert from "node:assert/strict";
import { timingSafeEqual } from "node:crypto";
import worker, { faxina } from "./src/index.js";

// Só o runtime dos Workers tem crypto.subtle.timingSafeEqual; no Node vem do node:crypto.
crypto.subtle.timingSafeEqual ??= (a, b) => timingSafeEqual(a, b);

const kv = new Map();
const env = {
  ACCOUNT_ID: "acc", ZONE_ID: "zona", DOMINIO: "exemplo.com", LIMITE_POR_HORA: "50", CF_API_TOKEN: "x",
  REGISTROS: {
    get: async (k, tipo) => (kv.has(k) ? (tipo === "json" ? JSON.parse(kv.get(k)) : kv.get(k)) : null),
    put: async (k, v) => void kv.set(k, v),
    delete: async (k) => void kv.delete(k),
  },
};
const tuneis = new Map(), dns = new Map(), configs = new Map();
let seq = 0;
globalThis.fetch = async (url, init) => {
  const u = new URL(url), m = init.method, c = init.body && JSON.parse(init.body);
  const ok = (result) => new Response(JSON.stringify({ success: true, result }));
  const p = u.pathname.replace("/client/v4", "");
  let r;
  if (p === "/accounts/acc/cfd_tunnel" && m === "GET") return ok([...tuneis.values()].filter((t) => !u.searchParams.get("name") || t.name === u.searchParams.get("name")));
  if (p === "/accounts/acc/cfd_tunnel" && m === "POST") {
    const t = { id: `t${++seq}`, name: c.name, status: "inactive", created_at: new Date().toISOString(), conns_active_at: null, conns_inactive_at: null };
    tuneis.set(t.id, t);
    return ok(t);
  }
  if ((r = p.match(/^\/accounts\/acc\/cfd_tunnel\/(\w+)\/configurations$/))) { configs.set(r[1], c.config); return ok({}); }
  if ((r = p.match(/^\/accounts\/acc\/cfd_tunnel\/(\w+)\/token$/))) return ok(`token-${r[1]}`);
  if ((r = p.match(/^\/accounts\/acc\/cfd_tunnel\/(\w+)\/connections$/))) return ok({});
  if ((r = p.match(/^\/accounts\/acc\/cfd_tunnel\/(\w+)$/)) && m === "DELETE") { tuneis.delete(r[1]); return ok({}); }
  if (p === "/zones/zona/dns_records" && m === "GET") return ok([...dns.values()].filter((d) => !u.searchParams.get("name") || d.name === u.searchParams.get("name")));
  if (p === "/zones/zona/dns_records" && m === "POST") { const d = { ...c, id: `d${++seq}` }; dns.set(d.id, d); return ok(d); }
  if ((r = p.match(/^\/zones\/zona\/dns_records\/(\w+)$/)) && m === "DELETE") { dns.delete(r[1]); return ok({}); }
  if ((r = p.match(/^\/zones\/zona\/dns_records\/(\w+)$/)) && m === "PATCH") { Object.assign(dns.get(r[1]), c); return ok(dns.get(r[1])); }
  throw new Error(`rota falsa ausente: ${m} ${p}`);
};
const chama = (metodo, caminho, corpo, ip = "1.1.1.1") => worker.fetch(new Request(`https://w${caminho}`, {
  method: metodo, body: JSON.stringify(corpo), headers: { "cf-connecting-ip": ip } }), env);

const nomes = () => [...dns.values()].map((x) => x.name).sort();
kv.set("convite:convite-teste", JSON.stringify({ nome: "Pedro" }));
const id = "abc123def456", segredo = "a".repeat(64), convite = "Convite-Teste"; // código não diferencia maiúsculas

let r = await chama("POST", "/registrar", { id, segredo, porta: 47811 }); // sem convite
assert.deepEqual([r.status, (await r.json()).erro], [403, "convite"]);
r = await chama("POST", "/registrar", { id, segredo, porta: 47811, convite: "errado" });
assert.equal(r.status, 403);
r = await chama("POST", "/registrar", { id, segredo, porta: 47811, convite });
assert.equal(r.status, 200);
const d = await r.json();
assert.equal(d.url, `https://${id}.exemplo.com`);
assert.deepEqual(d.sites, [1]);                       // a vaga s1 nasce com o registro (sem 530 no 1º site)
assert.deepEqual(nomes(), [`${id}-s1.exemplo.com`, `${id}.exemplo.com`]);
assert.ok([...dns.values()].every((x) => x.content === "t1.cfargotunnel.com"));
assert.deepEqual(configs.get("t1").ingress, [{ service: "http://localhost:47811" }]); // uma regra: o porteiro separa
assert.equal(JSON.parse(kv.get(`id:${id}`)).convite, "convite-teste");

r = await chama("POST", "/registrar", { id, segredo, porta: 47812 }); // idempotente, porta nova, convite já guardado
assert.equal((await r.json()).tunnel_token, d.tunnel_token);
assert.equal(tuneis.size, 1); assert.equal(dns.size, 2);
assert.equal(configs.get("t1").ingress[0].service, "http://localhost:47812");

r = await chama("POST", "/site", { id, segredo, n: 2 });            // vaga nova
assert.deepEqual(await r.json(), { url: `https://${id}-s2.exemplo.com`, sites: [1, 2] });
r = await chama("POST", "/site", { id, segredo, n: 2 });            // repetir não duplica
assert.equal(dns.size, 3);
assert.equal((await chama("POST", "/site", { id, segredo, n: 6 })).status, 400); // acima do LIMITE_SITES (5)
assert.equal((await chama("POST", "/site", { id: "naoexiste123", segredo, n: 1 })).status, 404);

r = await chama("POST", "/registrar", { id, segredo: "b".repeat(64), porta: 1 }); // dono errado
assert.equal(r.status, 403);
assert.equal((await chama("POST", "/site", { id, segredo: "b".repeat(64), n: 3 })).status, 403);
r = await chama("DELETE", "/registro", { id, segredo: "b".repeat(64) });
assert.equal(r.status, 403);

r = await chama("POST", "/registrar", { id: "outroid12345", segredo, porta: 47811, convite }); // 2ª instalação
assert.equal((await r.json()).url, "https://outroid12345.exemplo.com");
assert.equal(tuneis.size, 2);

r = await chama("DELETE", "/registro", { id, segredo });            // apaga túnel, API e as duas vagas
assert.equal(r.status, 200);
assert.equal(tuneis.size, 1); assert.deepEqual(nomes(), ["outroid12345-s1.exemplo.com", "outroid12345.exemplo.com"]);
assert.equal(kv.has(`id:${id}`), false);

// Convite revogado: a instalação dela não renova nem cria vaga; quem tem outro convite segue
kv.delete("convite:convite-teste");
assert.deepEqual([(r = await chama("POST", "/registrar", { id: "outroid12345", segredo, porta: 1 })).status, (await r.json()).erro], [403, "convite"]);
assert.equal((await chama("POST", "/site", { id: "outroid12345", segredo, n: 2 })).status, 403);
kv.set("convite:convite-teste", JSON.stringify({ nome: "Pedro" }));

// Registro de antes dos convites (sem código no KV) continua valendo
kv.set("id:antigo123456", JSON.stringify({ tunnel_id: "tx", slug: "antigo123456", hash: await (async () => {
  const b = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(segredo));
  return [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, "0")).join("");
})() }));
r = await chama("POST", "/registrar", { id: "antigo123456", segredo, porta: 1 });
assert.equal(r.status, 200);
assert.deepEqual((await r.json()).sites, [1]);                     // e ganha a vaga s1

// CNAME alheio com o mesmo nome (o site do dono do domínio): recusa, não sobrescreve
dns.set("alheio", { id: "alheio", type: "CNAME", name: "siteantigo12.exemplo.com", content: "outro.exemplo.net" });
r = await chama("POST", "/registrar", { id: "siteantigo12", segredo, porta: 1, convite });
assert.equal(r.status, 409);
assert.equal(dns.get("alheio").content, "outro.exemplo.net");

// Túnel apagado por fora (faxina, painel): o mesmo id volta com túnel novo e o mesmo endereço
{
  const reg = JSON.parse(kv.get("id:outroid12345"));
  tuneis.delete(reg.tunnel_id);
  kv.set("convite:convite-teste", JSON.stringify({ nome: "Pedro" }));
  r = await chama("POST", "/registrar", { id: "outroid12345", segredo, porta: 47811 });
  assert.equal(r.status, 200);
  const novo = JSON.parse(kv.get("id:outroid12345")).tunnel_id;
  assert.notEqual(novo, reg.tunnel_id);
  assert.ok(dns.size && [...dns.values()].filter((x) => x.name.startsWith("outroid12345")).every((x) => x.content === `${novo}.cfargotunnel.com`));
}

// Faxina: só forja-* sem conexão há mais de LIMPEZA_DIAS; leva os CNAMEs e o KV; o resto fica
{
  const dia = 86400000, agora = Date.now();
  const marca = (nome, campos) => Object.assign([...tuneis.values()].find((t) => t.name === nome), campos);
  marca("forja-outroid12345", { status: "down", conns_inactive_at: new Date(agora - 61 * dia).toISOString() });
  marca("forja-antigo123456", { status: "healthy", conns_active_at: new Date(agora - 90 * dia).toISOString() });
  tuneis.set("prod", { id: "prod", name: "igenda", status: "down", conns_inactive_at: new Date(agora - 400 * dia).toISOString() });
  tuneis.set("recente", { id: "recente", name: "forja-recente12345", status: "inactive", created_at: new Date(agora - 10 * dia).toISOString() });
  const apagados = await faxina({ ...env, LIMPEZA_DIAS: "60" }, agora);
  assert.deepEqual(apagados, ["forja-outroid12345"]); // conectado, de outra pessoa e recente ficam
  assert.ok(![...dns.values()].some((x) => x.name.startsWith("outroid12345")));
  assert.equal(kv.has("id:outroid12345"), false);
  assert.ok(tuneis.has("prod") && tuneis.has("recente"));
}

env.LIMITE_POR_HORA = "2";
await chama("POST", "/registrar", { id: "x" }, "9.9.9.9");
await chama("POST", "/registrar", { id: "x" }, "9.9.9.9");
assert.equal((await chama("POST", "/registrar", { id: "x" }, "9.9.9.9")).status, 429);
console.log("ok");
