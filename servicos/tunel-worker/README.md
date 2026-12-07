# forja-tunel — Cloudflare Tunnel por instalação

O Forja Mobile fala com o Forja Desktop pela rede local e, fora de casa, por um caminho escolhido na aba
**Celular** (modo de acesso): Tailscale, ou este Cloudflare Tunnel. O túnel existe porque a maioria das
conexões de casa no Brasil está atrás de CGNAT: abrir porta no roteador não adianta, e o PC precisa abrir a
conexão de saída. Com o túnel, cada instalação ganha `https://<id>.<seu-dominio>` sem VPN no celular.

## Peças

| Onde | O quê |
|---|---|
| Este Worker | Única peça com o token da API da Cloudflare. Cria/apaga túnel + CNAME e guarda `id → {tunnel_id, slug, hash do segredo}` no KV. |
| Forja Desktop (`backend/app/tunel.py`) | Gera `id`/`segredo` na 1ª vez, registra aqui, guarda o token do túnel cifrado (DPAPI) e roda `cloudflared tunnel run --token …` como processo filho. |
| Porteiro (`backend/app/mobile.py`) | Destino do túnel: só `/api`, com o token do celular exigido em toda requisição. |

O Forja nunca recebe o token da conta, só o do próprio túnel (que só serve para rodar aquele túnel).

## Rotas

- `POST /registrar` `{id, segredo, porta, convite?}` → `{url, tunnel_token}`. Idempotente: mesmo id e segredo
  devolvem o mesmo túnel (e regravam o ingress para a porta enviada). Segredo errado → 403.
- `DELETE /registro` `{id, segredo}` → apaga conexões, túnel, CNAME e o registro no KV.
- `GET /` → saúde.

Respostas de erro: `{erro: "..."}`. `403 {erro: "convite"}` = falta o código de convite certo.

## Limites

- Subdomínio de um nível (`<id>.dominio`): o certificado universal gratuito não cobre dois níveis.
- Conta gratuita: até 1000 túneis por conta; zonas novas no plano gratuito têm teto de registros DNS
  (200 nas criadas depois de set/2024). Cada instalação ocupa um de cada.
- Abuso: `LIMITE_POR_HORA` tentativas por IP (aproximado: KV é eventualmente consistente) e `CONVITE` opcional.
- Sites que o agente sobe (`serve_start`) não saem pelo túnel: ele só leva o `/api` do porteiro.
- Subdomínio recém-criado: nos primeiros 2–3 minutos a borda da Cloudflare alterna entre responder e dar
  530 ("Origin DNS error") enquanto o CNAME propaga. Passa sozinho; o app trata como PC fora do ar.
- O Worker só mexe em túneis `forja-<id>` e em CNAMEs com o comentário `Forja (tunel-worker)` (os que ele criou):
  um id que coincida com um registro que já existia na zona recebe 409, e o registro antigo fica como está.
- O plano gratuito de Workers aceita 100 mil requisições/dia; KV gratuito, 1000 gravações/dia (cada tentativa
  grava o contador do IP). Folga grande para registro, que acontece uma vez por instalação.

## Implantação (uma vez, na conta do dono do domínio)

1. **Token da API** (Painel › Meu perfil › Tokens de API › Criar token › Personalizado):
   - Conta › **Cloudflare Tunnel › Editar**
   - Zona › **DNS › Editar**, restrito à zona do seu domínio.
   Guarde o valor só até o passo 5.
2. `cd servicos/tunel-worker` e `npx wrangler login` (abre o navegador).
3. `npx wrangler kv namespace create REGISTROS` e copie o `id` para `wrangler.toml`.
4. Preencha `ACCOUNT_ID`, `ZONE_ID` e `DOMINIO` no `wrangler.toml`.
5. `npx wrangler secret put CF_API_TOKEN` (cole o token quando pedir) e, se quiser convite,
   `npx wrangler secret put CONVITE`.
6. Troque `forja-tunel.druve.com.br` em `routes` (wrangler.toml) por `forja-tunel.<seu-dominio>` e rode
   `npx wrangler deploy`: o Worker passa a atender nesse subdomínio (a Cloudflare cria o DNS e o certificado).
7. No Forja, o endereço do Worker é `TUNEL_WORKER` em `backend/app/tunel.py` (ou `FORJA_TUNEL_WORKER` no
   ambiente).

Teste rápido: `curl https://forja-tunel.<seu-dominio>/` → `{"servico":"forja-tunel","ok":true,"token_configurado":true}`.
