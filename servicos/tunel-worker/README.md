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

## Sites do agente: vagas

O site que o agente sobe (`serve_start`, `npm run dev`) abre no celular em `https://<id>-s<n>.<dominio>`. O túnel
tem uma regra só (tudo → porteiro do PC), e o porteiro reconhece o Host de uma vaga e repassa ao
`localhost:<porta>` daquele site (`mobile._site_pelo_tunel`). A vaga é da instalação, não do site: quando um site
para, o próximo herda a vaga e o endereço, que já está propagado no DNS (subdomínio novo dá 530 nos primeiros
minutos). A `s1` nasce com o registro; outras só quando há mais de um site vivo ao mesmo tempo
(`POST /site`). O site fica na internet, então só abre com o token do celular: o app abre `…?t=<token>`, o
porteiro troca por cookie `Secure; HttpOnly` e tira o token da URL; sem cookie, 403.

## Convites (um por pessoa)

Instalação nova só registra com um código que exista no KV (`convite:<codigo>`). Pelo `npm run convite`:

```
npm run convite -- criar <codigo> "<nome>"
npm run convite -- listar
npm run convite -- revogar <codigo>
```

Revogar impede a pessoa de registrar instalação nova, renovar a dela (troca de porta) e criar vagas de site. O
túnel que já está rodando continua até ser removido no painel (Zero Trust › Redes › Túneis, `forja-<id>`).
Registros de antes dos convites (sem código) continuam valendo.

## Limpeza do que foi abandonado

- **Faxina diária** (Cron Trigger, 06:17 UTC): túnel `forja-<id>` sem conexão há mais de `LIMPEZA_DIAS` (60) é
  apagado com os CNAMEs dele e o registro no KV, até 5 por rodada. Túneis com outro nome não entram.
- **Desinstalador** do Forja (`installer/installer.nsh`, `customRemoveFiles`): antes de apagar os arquivos roda
  `python -m app.tunel desinstalar`, que chama `DELETE /registro` e volta o modo do celular para "só rede local".
  Na atualização não roda. Sem internet, desiste calado e a faxina cobre.
- **Volta depois da faxina**: o Forja renova o registro sempre que sobe o cloudflared; o registro procura o túnel
  pelo nome e recria se ele não existe mais, então o PC que voltou ganha o mesmo endereço (se o convite vale).

## Rotas

- `POST /registrar` `{id, segredo, porta, convite}` → `{url, tunnel_token, sites}` (convite só na 1ª vez). Idempotente: mesmo id e segredo
  devolvem o mesmo túnel (e regravam o ingress para a porta enviada). Segredo errado → 403.
- `POST /site` `{id, segredo, n}` → cria a vaga de site n (CNAME `<id>-s<n>`), de 1 a `LIMITE_SITES`.
- `DELETE /registro` `{id, segredo}` → apaga conexões, túnel, todos os CNAMEs e o registro no KV.
- `GET /` → saúde.

Respostas de erro: `{erro: "..."}`. `403 {erro: "convite"}` = convite ausente, inexistente ou revogado.

## Limites

- Subdomínio de um nível (`<id>.dominio`): o certificado universal gratuito não cobre dois níveis.
- Conta gratuita: até 1000 túneis por conta; zonas novas no plano gratuito têm teto de registros DNS
  (200 nas criadas depois de set/2024). Cada instalação ocupa um de cada.
- Abuso: `LIMITE_POR_HORA` (30) tentativas por IP (aproximado: KV é eventualmente consistente) e `CONVITE` opcional.
- Sites do agente saem por vagas (`<id>-s1` … `<id>-s5`, `LIMITE_SITES`), reaproveitadas: ver abaixo.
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
5. `npx wrangler secret put CF_API_TOKEN` (cole o token com clique direito ou Ctrl+Shift+V; o `GET /` diz
   `token_configurado`) e crie o primeiro convite: `npm run convite -- criar <codigo> "<nome>"`.
6. Troque `forja-tunel.druve.com.br` em `routes` (wrangler.toml) por `forja-tunel.<seu-dominio>` e rode
   `npx wrangler deploy`: o Worker passa a atender nesse subdomínio (a Cloudflare cria o DNS e o certificado).
7. No Forja, o endereço do Worker é `TUNEL_WORKER` em `backend/app/tunel.py` (ou `FORJA_TUNEL_WORKER` no
   ambiente).

Teste rápido: `curl https://forja-tunel.<seu-dominio>/` → `{"servico":"forja-tunel","ok":true,"token_configurado":true}`.
