// Teste do Worker sem Cloudflare: API e KV em memória. `node teste.mjs` (Node 20+).
import assert from "node:assert/strict";
import { timingSafeEqual } from "node:crypto";
import worker from "./src/index.js";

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
  if (p === "/accounts/acc/cfd_tunnel" && m === "GET") return ok([...tuneis.values()].filter((t) => t.name === u.searchParams.get("name")));
  if (p === "/accounts/acc/cfd_tunnel" && m === "POST") { const t = { id: `t${++seq}`, name: c.name }; tuneis.set(t.id, t); return ok(t); }
  if ((r = p.match(/^\/accounts\/acc\/cfd_tunnel\/(\w+)\/configurations$/))) { configs.set(r[1], c.config); return ok({}); }
  if ((r = p.match(/^\/accounts\/acc\/cfd_tunnel\/(\w+)\/token$/))) return ok(`token-${r[1]}`);
  if ((r = p.match(/^\/accounts\/acc\/cfd_tunnel\/(\w+)\/connections$/))) return ok({});
  if ((r = p.match(/^\/accounts\/acc\/cfd_tunnel\/(\w+)$/)) && m === "DELETE") { tuneis.delete(r[1]); return ok({}); }
  if (p === "/zones/zona/dns_records" && m === "GET") return ok([...dns.values()].filter((d) => d.name === u.searchParams.get("name")));
  if (p === "/zones/zona/dns_records" && m === "POST") { const d = { ...c, id: `d${++seq}` }; dns.set(d.id, d); return ok(d); }
  if ((r = p.match(/^\/zones\/zona\/dns_records\/(\w+)$/)) && m === "DELETE") { dns.delete(r[1]); return ok({}); }
  throw new Error(`rota falsa ausente: ${m} ${p}`);
};
const chama = (metodo, caminho, corpo, ip = "1.1.1.1") => worker.fetch(new Request(`https://w${caminho}`, {
  method: metodo, body: JSON.stringify(corpo), headers: { "cf-connecting-ip": ip } }), env);

const id = "abc123def456", segredo = "a".repeat(64);
let r = await chama("POST", "/registrar", { id, segredo, porta: 47811 });
assert.equal(r.status, 200);
const d = await r.json();
assert.equal(d.url, `https://${id}.exemplo.com`);
assert.equal(dns.size, 1);
assert.equal([...dns.values()][0].content, "t1.cfargotunnel.com");
assert.equal(configs.get("t1").ingress[0].service, "http://localhost:47811");

r = await chama("POST", "/registrar", { id, segredo, porta: 47812 }); // idempotente, porta nova
assert.equal((await r.json()).tunnel_token, d.tunnel_token);
assert.equal(tuneis.size, 1); assert.equal(dns.size, 1);
assert.equal(configs.get("t1").ingress[0].service, "http://localhost:47812");

r = await chama("POST", "/registrar", { id, segredo: "b".repeat(64), porta: 1 }); // dono errado
assert.equal(r.status, 403);
r = await chama("DELETE", "/registro", { id, segredo: "b".repeat(64) });
assert.equal(r.status, 403);

r = await chama("POST", "/registrar", { id: "outroid12345", segredo, porta: 47811 }); // 2ª instalação
assert.equal((await r.json()).url, "https://outroid12345.exemplo.com");
assert.equal(tuneis.size, 2);

r = await chama("DELETE", "/registro", { id, segredo });
assert.equal(r.status, 200);
assert.equal(tuneis.size, 1); assert.equal(dns.size, 1); assert.equal(kv.has(`id:${id}`), false);

// CNAME alheio com o mesmo nome (o site do dono do domínio): recusa, não sobrescreve
dns.set("alheio", { id: "alheio", type: "CNAME", name: "siteantigo12.exemplo.com", content: "outro.exemplo.net" });
r = await chama("POST", "/registrar", { id: "siteantigo12", segredo, porta: 1 });
assert.equal(r.status, 409);
assert.equal(dns.get("alheio").content, "outro.exemplo.net");

env.CONVITE = "segredo-do-convite";
r = await chama("POST", "/registrar", { id: "novo12345678", segredo, porta: 1 });
assert.deepEqual([r.status, (await r.json()).erro], [403, "convite"]);
r = await chama("POST", "/registrar", { id: "novo12345678", segredo, porta: 1, convite: "segredo-do-convite" });
assert.equal(r.status, 200);

env.LIMITE_POR_HORA = "2";
await chama("POST", "/registrar", { id: "x" }, "9.9.9.9");
await chama("POST", "/registrar", { id: "x" }, "9.9.9.9");
assert.equal((await chama("POST", "/registrar", { id: "x" }, "9.9.9.9")).status, 429);
console.log("ok");
