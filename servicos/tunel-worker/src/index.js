/**
 * Provisionamento de Cloudflare Tunnel para o Forja Desktop: um túnel e um subdomínio por instalação.
 *
 * Por que existe: o celular precisa alcançar o PC de fora de casa, e a maioria das conexões residenciais no
 * Brasil fica atrás de CGNAT (abrir porta no roteador não adianta). Com o Cloudflare Tunnel o PC abre a conexão
 * de SAÍDA (`cloudflared tunnel run --token …`) e a Cloudflare entrega `https://<id>.<DOMINIO>` a ela.
 * Criar túnel e DNS pede um token da API da conta Cloudflare, que não pode ir para dentro do app distribuído:
 * qualquer instalação teria a conta inteira. Por isso só este Worker guarda o token (secret CF_API_TOKEN), e o
 * Forja recebe apenas o token do PRÓPRIO túnel, que só serve para rodar aquele túnel.
 *
 * Fluxo de registro (POST /registrar, corpo {id, segredo, porta, convite?}):
 *   1. O Forja gera `id` (12 caracteres [a-z0-9]) e `segredo` (64 hex) na 1ª vez e guarda no PC.
 *   2. Sem registro no KV: cria o túnel `forja-<id>` (config_src "cloudflare", configurado pela API) e grava
 *      id → {tunnel_id, slug, hash do segredo}. Com registro: confere o hash e reaproveita o túnel.
 *   3. Sempre (idempotente): regrava o ingress `https://<id>.<DOMINIO>` → `http://localhost:<porta>` (a porta
 *      do porteiro do celular pode mudar, ex. instância de validação em 47812) e garante o CNAME com proxy
 *      para `<tunnel_id>.cfargotunnel.com`.
 *   4. Devolve {url, tunnel_token}.
 * DELETE /registro, corpo {id, segredo}: apaga conexões, túnel, CNAME e a chave no KV.
 *
 * Limites:
 *   - Subdomínio de um nível só (`<id>.dominio`): o certificado universal gratuito cobre `*.dominio`, não
 *     `*.x.dominio`.
 *   - A conta gratuita tem teto de túneis e a zona tem teto de registros DNS (ver README); quem passa disso
 *     recebe o erro da API da Cloudflare repassado.
 *   - Abuso: limite por IP (KV, janela de 1 hora, LIMITE_POR_HORA) e código de convite opcional (CONVITE). O KV
 *     é eventualmente consistente: o limite é aproximado, suficiente para barrar script, não um atacante
 *     distribuído. Quem tem o convite cria túneis à vontade dentro do limite.
 *   - O Worker não vê o tráfego do celular: ele só cria e apaga. O PC autentica o celular pelo token dele.
 */

const API = "https://api.cloudflare.com/client/v4";
const ID = /^[a-z0-9]{12}$/;
const SEGREDO = /^[0-9a-f]{64}$/;
// Marca dos CNAMEs que este Worker criou: registro DNS sem ela (o site do dono do domínio) nunca é alterado.
const MARCA = "Forja (tunel-worker)";

const json = (dados, status = 200) =>
  new Response(JSON.stringify(dados), { status, headers: { "content-type": "application/json" } });

class Erro extends Error {
  constructor(status, msg) { super(msg); this.status = status; }
}

/** Chamada à API da Cloudflare; erro dela vira Erro 502 com a mensagem original (ajuda a ver teto de conta). */
async function cf(env, metodo, caminho, corpo) {
  const r = await fetch(`${API}${caminho}`, {
    method: metodo,
    // trim: colar o token no `wrangler secret put` do Windows pode trazer espaço ou quebra de linha junto
    headers: { authorization: `Bearer ${(env.CF_API_TOKEN || "").trim()}`, "content-type": "application/json" },
    body: corpo === undefined ? undefined : JSON.stringify(corpo),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || d.success === false) {
    const msg = (d.errors || []).map((e) => `${e.code}: ${e.message}`).join("; ") || `HTTP ${r.status}`;
    throw new Erro(502, `Cloudflare recusou (${metodo} ${caminho.split("?")[0]}): ${msg}`);
  }
  return d.result;
}

async function hash(segredo) {
  const b = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(segredo));
  return [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, "0")).join("");
}

function iguais(a, b) {
  const ea = new TextEncoder().encode(a), eb = new TextEncoder().encode(b);
  return ea.length === eb.length && crypto.subtle.timingSafeEqual(ea, eb);
}

/** Conta a tentativa do IP na hora corrente; acima do limite, 429. */
async function limita(env, req) {
  const ip = req.headers.get("cf-connecting-ip") || "?";
  const chave = `rl:${ip}:${Math.floor(Date.now() / 3600000)}`;
  const n = Number(await env.REGISTROS.get(chave)) || 0;
  if (n >= Number(env.LIMITE_POR_HORA || 10)) throw new Erro(429, "Muitas tentativas deste endereço. Tente daqui a uma hora.");
  await env.REGISTROS.put(chave, String(n + 1), { expirationTtl: 3700 });
}

/** Corpo validado e o registro do id no KV, já com o segredo conferido (null se o id ainda não existe). */
async function entrada(env, req) {
  const b = await req.json().catch(() => null);
  if (!b || !ID.test(b.id || "") || !SEGREDO.test(b.segredo || "")) throw new Erro(400, "id ou segredo inválido");
  const reg = await env.REGISTROS.get(`id:${b.id}`, "json");
  if (reg && !iguais(reg.hash, await hash(b.segredo))) throw new Erro(403, "Segredo não confere com este id");
  return { b, reg };
}

async function cnameDe(env, nome) {
  const r = await cf(env, "GET", `/zones/${env.ZONE_ID}/dns_records?type=CNAME&name=${encodeURIComponent(nome)}`);
  return r[0] || null;
}

async function registrar(env, req) {
  const { b, reg: antigo } = await entrada(env, req);
  if (env.CONVITE && !iguais(String(b.convite || ""), env.CONVITE)) throw new Erro(403, "convite");
  const porta = Number(b.porta);
  if (!Number.isInteger(porta) || porta < 1 || porta > 65535) throw new Erro(400, "porta inválida");
  const conta = `/accounts/${env.ACCOUNT_ID}/cfd_tunnel`;
  let reg = antigo;
  if (!reg) {
    // Túnel já criado numa chamada que caiu antes de gravar o KV: reaproveita em vez de bater no nome repetido.
    const nome = `forja-${b.id}`;
    const [existente] = await cf(env, "GET", `${conta}?name=${nome}&is_deleted=false`);
    const t = existente || await cf(env, "POST", conta, { name: nome, config_src: "cloudflare" });
    reg = { tunnel_id: t.id, slug: b.id, hash: await hash(b.segredo), criado: new Date().toISOString() };
    await env.REGISTROS.put(`id:${b.id}`, JSON.stringify(reg));
  }
  const host = `${reg.slug}.${env.DOMINIO}`;
  await cf(env, "PUT", `${conta}/${reg.tunnel_id}/configurations`, {
    // localhost e não 127.0.0.1: o cloudflared roda no próprio PC do Forja, ao lado do porteiro.
    config: { ingress: [{ hostname: host, service: `http://localhost:${porta}` }, { service: "http_status:404" }] },
  });
  const alvo = `${reg.tunnel_id}.cfargotunnel.com`;
  const dns = await cnameDe(env, host);
  if (dns && dns.comment !== MARCA) throw new Erro(409, `${host} já existe na zona e não é do Forja`);
  if (!dns) await cf(env, "POST", `/zones/${env.ZONE_ID}/dns_records`, { type: "CNAME", name: host, content: alvo, proxied: true, comment: MARCA });
  else if (dns.content !== alvo || !dns.proxied) await cf(env, "PATCH", `/zones/${env.ZONE_ID}/dns_records/${dns.id}`, { content: alvo, proxied: true });
  const token = await cf(env, "GET", `${conta}/${reg.tunnel_id}/token`);
  return json({ url: `https://${host}`, tunnel_token: token });
}

async function remover(env, req) {
  const { b, reg } = await entrada(env, req);
  if (!reg) return json({ ok: true }); // nada a apagar: idempotente
  const conta = `/accounts/${env.ACCOUNT_ID}/cfd_tunnel/${reg.tunnel_id}`;
  const dns = await cnameDe(env, `${reg.slug}.${env.DOMINIO}`);
  if (dns && dns.comment === MARCA) await cf(env, "DELETE", `/zones/${env.ZONE_ID}/dns_records/${dns.id}`);
  // O túnel com o cloudflared ainda ligado não apaga: derruba as conexões antes.
  await cf(env, "DELETE", `${conta}/connections`).catch(() => {});
  await cf(env, "DELETE", conta).catch((e) => { if (!/not found|1003/i.test(e.message)) throw e; });
  await env.REGISTROS.delete(`id:${b.id}`);
  return json({ ok: true });
}

export default {
  async fetch(req, env) {
    const { pathname } = new URL(req.url);
    try {
      if (req.method === "POST" && pathname === "/registrar") { await limita(env, req); return await registrar(env, req); }
      if (req.method === "DELETE" && pathname === "/registro") { await limita(env, req); return await remover(env, req); }
      // token_configurado: diagnóstico da implantação (o secret existe e não é vazio), sem expor nada dele
      if (req.method === "GET" && pathname === "/") return json({ servico: "forja-tunel", ok: true, token_configurado: !!(env.CF_API_TOKEN || "").trim() });
      return json({ erro: "rota desconhecida" }, 404);
    } catch (e) {
      return json({ erro: e.message }, e.status || 500);
    }
  },
};
