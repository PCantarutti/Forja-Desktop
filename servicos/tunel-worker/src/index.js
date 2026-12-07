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
 *   2. Sem registro no KV: exige um convite válido, cria o túnel `forja-<id>` (config_src "cloudflare",
 *      configurado pela API) e grava id → {tunnel_id, slug, hash do segredo, convite, sites}. Com registro:
 *      confere o hash e reaproveita o túnel.
 *   3. Sempre (idempotente): regrava o ingress, uma regra só, tudo → `http://localhost:<porta>` (o porteiro do
 *      celular, que separa a API dos sites pelo Host) e garante os CNAMEs com proxy para
 *      `<tunnel_id>.cfargotunnel.com`: o da API e os das vagas de site já criadas (a `s1` nasce no registro).
 *   4. Devolve {url, tunnel_token, sites}.
 * POST /site, corpo {id, segredo, n}: cria a vaga de site n (CNAME `<id>-s<n>`), até LIMITE_SITES por instalação.
 *   As vagas não são apagadas quando o site para: o PC aponta a vaga livre para o próximo site e o endereço já
 *   está propagado (subdomínio novo dá 530 "Origin DNS error" nos primeiros minutos).
 * DELETE /registro, corpo {id, segredo}: apaga conexões, túnel, CNAMEs e a chave no KV.
 *
 * Faxina (Cron Trigger diário, `faxina`): instalação desinstalada sem internet, ou PC que sumiu, deixaria túnel e
 * CNAMEs para sempre. Túnel `forja-*` sem conexão há mais de LIMPEZA_DIAS (60) é apagado com os CNAMEs dele e a
 * chave no KV, até 5 por rodada (o plano gratuito dá 50 subrequisições por execução). Se o PC voltar, o Forja
 * renova o registro ao subir o cloudflared e o mesmo id ganha túnel novo e o mesmo endereço (convite ainda vale).
 *
 * Convites (um por pessoa): chave `convite:<codigo>` no KV → {nome, criado}. Instalação nova só registra com um
 * código que exista; o registro guarda o código. Revogar = apagar a chave (scripts/convites.mjs): a pessoa não
 * registra instalação nova nem cria vaga, e o túnel dela deixa de ser renovado (o que já roda segue até ser
 * removido no painel). Registros de antes dos convites (sem código) continuam valendo.
 *
 * Limites:
 *   - Subdomínio de um nível só (`<id>.dominio`, `<id>-s1.dominio`): o certificado universal gratuito cobre
 *     `*.dominio`, não `*.x.dominio`.
 *   - A conta gratuita tem teto de túneis e a zona tem teto de registros DNS (ver README): cada instalação usa
 *     1 túnel e 1 + vagas CNAMEs. Quem passa do teto recebe o erro da API da Cloudflare repassado.
 *   - Abuso: limite por IP (KV, janela de 1 hora, LIMITE_POR_HORA) e convite. O KV é eventualmente consistente:
 *     o limite é aproximado, suficiente para barrar script, não um atacante distribuído.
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

/** 403 "convite" quando o código não existe (nunca existiu ou foi revogado). A busca é pela chave exata no KV. */
async function exigeConvite(env, codigo) {
  if (!codigo || !(await env.REGISTROS.get(`convite:${String(codigo).toLowerCase()}`))) throw new Erro(403, "convite");
}

async function cnameDe(env, nome) {
  const r = await cf(env, "GET", `/zones/${env.ZONE_ID}/dns_records?type=CNAME&name=${encodeURIComponent(nome)}`);
  return r[0] || null;
}

/** CNAME com proxy para o túnel; só cria ou corrige os que têm a MARCA (409 se o nome já é de outra pessoa). */
async function garanteCname(env, host, alvo) {
  const dns = await cnameDe(env, host);
  if (dns && dns.comment !== MARCA) throw new Erro(409, `${host} já existe na zona e não é do Forja`);
  if (!dns) await cf(env, "POST", `/zones/${env.ZONE_ID}/dns_records`, { type: "CNAME", name: host, content: alvo, proxied: true, comment: MARCA });
  else if (dns.content !== alvo || !dns.proxied) await cf(env, "PATCH", `/zones/${env.ZONE_ID}/dns_records/${dns.id}`, { content: alvo, proxied: true });
}

const hostDe = (env, reg, n) => `${reg.slug}${n ? `-s${n}` : ""}.${env.DOMINIO}`;

async function registrar(env, req) {
  const { b, reg: antigo } = await entrada(env, req);
  if (!antigo) await exigeConvite(env, b.convite);
  else if (antigo.convite) await exigeConvite(env, antigo.convite); // revogado: não renova
  const porta = Number(b.porta);
  if (!Number.isInteger(porta) || porta < 1 || porta > 65535) throw new Erro(400, "porta inválida");
  const conta = `/accounts/${env.ACCOUNT_ID}/cfd_tunnel`;
  // O túnel pelo nome, sempre: reaproveita o que uma chamada que caiu antes de gravar o KV criou, e recria o que a
  // faxina ou alguém no painel apagou (o registro no KV apontaria para um túnel que não existe mais).
  const nome = `forja-${b.id}`;
  const [existente] = await cf(env, "GET", `${conta}?name=${nome}&is_deleted=false`);
  const t = existente || await cf(env, "POST", conta, { name: nome, config_src: "cloudflare" });
  const reg = antigo || { slug: b.id, hash: await hash(b.segredo), convite: String(b.convite).toLowerCase(),
                          criado: new Date().toISOString() };
  if (reg.tunnel_id !== t.id || !reg.sites) {
    reg.tunnel_id = t.id;
    reg.sites = reg.sites || [1];   // registro de antes das vagas também ganha a s1
    await env.REGISTROS.put(`id:${b.id}`, JSON.stringify(reg));
  }
  await cf(env, "PUT", `${conta}/${reg.tunnel_id}/configurations`, {
    // Uma regra só, sem hostname: a API e todas as vagas de site chegam ao porteiro (localhost, o cloudflared roda
    // no próprio PC), que escolhe pelo Host. Só os CNAMEs deste registro apontam para este túnel.
    config: { ingress: [{ service: `http://localhost:${porta}` }] },
  });
  const alvo = `${reg.tunnel_id}.cfargotunnel.com`;
  for (const n of [0, ...reg.sites]) await garanteCname(env, hostDe(env, reg, n), alvo);
  const token = await cf(env, "GET", `${conta}/${reg.tunnel_id}/token`);
  return json({ url: `https://${hostDe(env, reg, 0)}`, tunnel_token: token, sites: reg.sites });
}

async function site(env, req) {
  const { b, reg } = await entrada(env, req);
  if (!reg) throw new Erro(404, "Instalação não registrada");
  if (reg.convite) await exigeConvite(env, reg.convite);
  const n = Number(b.n), limite = Number(env.LIMITE_SITES || 5);
  if (!Number.isInteger(n) || n < 1 || n > limite) throw new Erro(400, `vaga deve ser de 1 a ${limite}`);
  await garanteCname(env, hostDe(env, reg, n), `${reg.tunnel_id}.cfargotunnel.com`);
  if (!reg.sites.includes(n)) {
    reg.sites.push(n);
    await env.REGISTROS.put(`id:${b.id}`, JSON.stringify(reg));
  }
  return json({ url: `https://${hostDe(env, reg, n)}`, sites: reg.sites });
}

async function remover(env, req) {
  const { b, reg } = await entrada(env, req);
  if (!reg) return json({ ok: true }); // nada a apagar: idempotente
  const conta = `/accounts/${env.ACCOUNT_ID}/cfd_tunnel/${reg.tunnel_id}`;
  for (const n of [0, ...(reg.sites || [])]) {
    const dns = await cnameDe(env, hostDe(env, reg, n));
    if (dns && dns.comment === MARCA) await cf(env, "DELETE", `/zones/${env.ZONE_ID}/dns_records/${dns.id}`);
  }
  // O túnel com o cloudflared ainda ligado não apaga: derruba as conexões antes.
  await cf(env, "DELETE", `${conta}/connections`).catch(() => {});
  await cf(env, "DELETE", conta).catch((e) => { if (!/not found|1003/i.test(e.message)) throw e; });
  await env.REGISTROS.delete(`id:${b.id}`);
  return json({ ok: true });
}

/** Apaga as instalações abandonadas (ver cabeçalho). Devolve os nomes dos túneis apagados. */
export async function faxina(env, agora = Date.now()) {
  const limite = agora - Number(env.LIMPEZA_DIAS || 60) * 86400000;
  const tuneis = await cf(env, "GET", `/accounts/${env.ACCOUNT_ID}/cfd_tunnel?is_deleted=false&per_page=1000`);
  const velhos = tuneis.filter((t) => /^forja-[a-z0-9]{12}$/.test(t.name) && !["healthy", "degraded"].includes(t.status)
    // desde quando está sem conexão; o que nunca conectou conta da criação
    && Date.parse(t.conns_inactive_at || t.conns_active_at || t.created_at) < limite).slice(0, 5);
  if (!velhos.length) return [];
  const dns = (await cf(env, "GET", `/zones/${env.ZONE_ID}/dns_records?type=CNAME&per_page=1000`)).filter((d) => d.comment === MARCA);
  for (const t of velhos) {
    for (const d of dns.filter((d) => d.content === `${t.id}.cfargotunnel.com`)) await cf(env, "DELETE", `/zones/${env.ZONE_ID}/dns_records/${d.id}`);
    await cf(env, "DELETE", `/accounts/${env.ACCOUNT_ID}/cfd_tunnel/${t.id}/connections`).catch(() => {});
    await cf(env, "DELETE", `/accounts/${env.ACCOUNT_ID}/cfd_tunnel/${t.id}`);
    await env.REGISTROS.delete(`id:${t.name.slice("forja-".length)}`);
  }
  console.log(`faxina: ${velhos.map((t) => t.name).join(", ")}`);
  return velhos.map((t) => t.name);
}

export default {
  async scheduled(evento, env, ctx) {
    ctx.waitUntil(faxina(env));
  },
  async fetch(req, env) {
    const { pathname } = new URL(req.url);
    try {
      if (req.method === "POST" && pathname === "/registrar") { await limita(env, req); return await registrar(env, req); }
      if (req.method === "POST" && pathname === "/site") { await limita(env, req); return await site(env, req); }
      if (req.method === "DELETE" && pathname === "/registro") { await limita(env, req); return await remover(env, req); }
      // token_configurado: diagnóstico da implantação (o secret existe e não é vazio), sem expor nada dele
      if (req.method === "GET" && pathname === "/") return json({ servico: "forja-tunel", ok: true, token_configurado: !!(env.CF_API_TOKEN || "").trim() });
      return json({ erro: "rota desconhecida" }, 404);
    } catch (e) {
      return json({ erro: e.message }, e.status || 500);
    }
  },
};
