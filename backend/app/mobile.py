"""Forja no celular: token estável para o app pareado e push pela Expo quando a IA precisa de você.

O token do Electron (config.API_TOKEN) muda a cada execução e só chega à interface pelo preload; o
celular precisa de um que sobreviva ao reinício. Ele fica num arquivo em DATA_DIR e vai para o app
pelo QR da aba Celular. Revogar = gerar outro (o app antigo passa a levar 403).

Acesso de fora de casa: o MODO escolhido na aba Celular (ver MODOS) decide o que vai no campo `url` do
pareamento. Em casa, opcionalmente, a rede local (ver LAN_PORTA): o app tenta ela primeiro e cai para `url`.
"""
from __future__ import annotations

import asyncio
import threading
import json
import os
import secrets
import shutil
import subprocess
import time

import httpx

from . import config, segredo

EXPO_PUSH = "https://exp.host/--/api/v2/push/send"
# Eventos que viram notificação: a IA parada esperando você, ou o turno terminado.
AVISA = {"approval_request": "Aprovação pendente", "plan_request": "Plano para aprovar",
         "question_request": "Pergunta para você", "done": "Turno terminado"}
_tasks: set[asyncio.Task] = set()  # referência forte: task solta pode ser coletada antes de terminar


def _token_file():
    return config.DATA_DIR / "mobile_token"


def _push_file():
    return config.DATA_DIR / "mobile_push.json"


_atual: str | None = None  # lido uma vez: o middleware consulta a cada requisição


def token() -> str:
    global _atual
    if _atual is None:
        f = _token_file()
        if not f.exists():
            f.write_text(segredo.cifrar(secrets.token_hex(32)), encoding="utf-8")
        guardado = f.read_text(encoding="utf-8").strip()
        _atual = segredo.decifrar(guardado)
        if not _atual:
            from . import servico
            if servico.eh_servico():   # sem login (S4U) o token não abre: nunca despareia; o celular volta no login
                _atual = secrets.token_hex(32)   # ponytail: só em memória, ninguém pareado conhece
                return _atual
            return rotate()   # cifrado por outra conta do Windows: não abre, e o celular pareia de novo
        if guardado == _atual:  # arquivo de antes da cifra: regrava cifrado, com o mesmo token
            f.write_text(segredo.cifrar(_atual), encoding="utf-8")
    return _atual


def rotate() -> str:
    """Novo token e nenhum aparelho registrado: o celular antigo precisa parear de novo."""
    global _atual
    _token_file().write_text(segredo.cifrar(secrets.token_hex(32)), encoding="utf-8")
    _push_file().unlink(missing_ok=True)
    _atual = None
    return token()


def _defaults_file():
    return config.DATA_DIR / "mobile_defaults.json"


def lembra(escolha: dict) -> None:
    """Provedor/modelo/permissão do último turno iniciado. A escolha mora no localStorage da interface do
    desktop; o celular manda prompt com ela. Em arquivo para sobreviver ao reinício do Forja."""
    _defaults_file().write_text(json.dumps(escolha), encoding="utf-8")


def defaults() -> dict:
    try:
        return json.loads(_defaults_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def devices() -> list[str]:
    try:
        return json.loads(_push_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def register(expo_token: str) -> None:
    lista = devices()
    if expo_token not in lista:
        _push_file().write_text(json.dumps(lista + [expo_token]), encoding="utf-8")


def unregister(expo_token: str) -> None:
    _push_file().write_text(json.dumps([t for t in devices() if t != expo_token]), encoding="utf-8")


# ── Modo de acesso de fora de casa ────────────────────────────────────────────────────────────────
# O modo decide o `url` do /api/mobile e do QR (o app tenta `lan` primeiro e cai nele):
#   local      — nenhum: o celular só fala com o PC na rede de casa.
#   cloudflare — Cloudflare Tunnel (tunel.py): https://<id>.<dominio>, sem VPN no celular; aponta para o porteiro.
#   tailscale  — https://<pc>.<tailnet>.ts.net (`tailscale serve` na porta do backend): exige o app e a VPN.
# Extensível: o próximo é "koyeb" (relay próprio). Basta a entrada aqui e o caso em url_remota/define_modo.
MODOS = {"local": "Só rede local", "cloudflare": "Cloudflare Tunnel", "tailscale": "Tailscale"}
MODO_PADRAO = "tailscale"  # quem já usava antes dos modos continua igual


def _modo_file():
    return config.DATA_DIR / "mobile_acesso"


def modo() -> str:
    try:
        m = _modo_file().read_text(encoding="utf-8").strip()
    except OSError:
        return MODO_PADRAO
    return m if m in MODOS else MODO_PADRAO


def url_remota() -> str | None:
    """O `url` do pareamento conforme o modo. No cloudflare, o endereço registrado (mesmo com o túnel caindo e
    voltando: o celular só tenta)."""
    from . import tunel
    m = modo()
    return tunel.url() if m == "cloudflare" else tailnet_url() if m == "tailscale" else None


def carimbo_acesso() -> str:
    """Campo barato do /api/activity: muda quando o modo ou o endereço do túnel muda, e o celular relê o
    /api/mobile (escolheBase) sem esperar cair a conexão. A tailnet não entra: custa um subprocesso."""
    from . import tunel
    m = modo()
    return f"{m}|{tunel.url() or ''}" if m == "cloudflare" else m


async def define_modo(app, m: str, convite: str = "") -> None:
    """Troca o modo. Para cloudflare registra (se preciso) e sobe o cloudflared; só grava o modo se subiu.
    Erro (convite, Worker fora, download) sobe para quem chamou e o modo anterior continua."""
    from . import tunel
    if m not in MODOS:
        raise ValueError(f"modo deve ser um de {', '.join(MODOS)}")
    if m == "cloudflare":
        if convite or not tunel.estado().get("token"):
            await asyncio.to_thread(tunel.registrar, LAN_PORTA, convite)
        await asyncio.to_thread(tunel.ligar, LAN_PORTA)
        _modo_file().write_text(m, encoding="utf-8")
        await reconcilia(app)          # porteiro em 127.0.0.1 (ou já na LAN) para o túnel ter onde chegar
    else:
        _modo_file().write_text(m, encoding="utf-8")
        await asyncio.to_thread(tunel.parar)
        await reconcilia(app)


def _tailscale() -> str:
    return shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"


def expose(port: int) -> str:
    """Publica a porta de um site do agente na tailnet (`tailscale serve --https=PORTA`); devolve a URL.

    Idempotente: repetir com a mesma porta só reafirma a regra. Fica publicada até `serve --https=PORTA off`.
    """
    base = tailnet_url()
    if not base:
        raise RuntimeError("Tailscale não está ativo neste PC")
    # localhost, e não 127.0.0.1: o Vite (Node 17+) escuta só em [::1], e o proxy do Tailscale apontado para
    # 127.0.0.1 devolvia 502 no celular. Com localhost ele tenta IPv6 e IPv4 ([::1] entre colchetes o
    # Tailscale reescreve sem eles e a URL fica inválida).
    out = subprocess.run([_tailscale(), "serve", "--bg", f"--https={port}", f"http://localhost:{port}"],
                         capture_output=True, text=True, timeout=15,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if out.returncode:
        raise RuntimeError((out.stderr or out.stdout).strip() or "tailscale serve falhou")
    return f"{base}:{port}"


def tailnet_url() -> str | None:
    """https://<pc>.<tailnet>.ts.net pelo `tailscale status`; None sem Tailscale instalado/logado.

    A porta do Forja (443 → backend) o usuário publica uma vez; as dos sites saem por `expose`.
    """
    try:
        out = subprocess.run([_tailscale(), "status", "--json"], capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        dns = json.loads(out.stdout)["Self"]["DNSName"].rstrip(".")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return None
    return f"https://{dns}" if dns else None


# ── Rede local ────────────────────────────────────────────────────────────────────────────────────
# Em casa o celular fala direto com o PC, sem ligar a VPN: um 2º uvicorn no mesmo processo (e no mesmo
# loop, porque os Runs usam asyncio.Condition do loop principal) escuta em 0.0.0.0:LAN_PORTA. O app do
# desktop continua em 127.0.0.1. Na LAN não há quem autentique o aparelho além do token, então o porteiro
# exige o token em TODA requisição — inclusive nas rotas que o desktop serve sem token (/api/files,
# imagens, /export) — e só serve /api. HTTP sem TLS: o token trafega aberto, aceitável na rede de casa.
# FORJA_LAN_PORTA: uma 2ª instância (validação, worktree) na mesma máquina não briga pela porta da 1ª.
LAN_PORTA = int(os.getenv("FORJA_LAN_PORTA") or 47811)
_lan: dict = {}  # {"server": uvicorn.Server, "task": asyncio.Task} enquanto ligado
# IP -> quando foi visto com o token certo: os sites na LAN (lan_site) só atendem o celular pareado.
_celulares: dict[str, float] = {}
CELULAR_VALE = 12 * 3600  # s
_sites: dict[int, dict] = {}  # porta do site -> {"porta": porta na LAN, "server", "task"}
SITES_LAN = range(47820, 47900)


def _lan_file():
    return config.DATA_DIR / "mobile_lan"


def lan_quer() -> bool:
    """A escolha da aba Celular (arquivo existe = ligado); sobrevive ao reinício."""
    return _lan_file().exists()


def lan_ip() -> str | None:
    """IP desta máquina na rede local (a interface da rota padrão). Nada de 100.64/10 (Tailscale)."""
    import ipaddress
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # UDP não manda pacote: só escolhe a interface
            ip = s.getsockname()[0]
    except OSError:
        return None
    end = ipaddress.ip_address(ip)
    return ip if end.is_private and end not in ipaddress.ip_network("100.64.0.0/10") else None


def lan_url() -> str | None:
    ip = lan_ip()
    return f"http://{ip}:{LAN_PORTA}" if _lan.get("host") == "0.0.0.0" and ip else None


def _host_quer() -> str | None:
    """Onde o porteiro deve escutar. Rede local ligada: todas as interfaces. Só o túnel: 127.0.0.1 (o
    cloudflared está nesta máquina, e o porteiro não fica aberto na LAN sem a pessoa ter ligado a rede local)."""
    if lan_quer():
        return "0.0.0.0"
    return "127.0.0.1" if modo() == "cloudflare" else None


COOKIE_SITE = "forja_site"


async def _site_pelo_tunel(scope, receive, send, porta: int) -> None:
    """Site do agente numa vaga do túnel (tunel.site). Fica na internet, então só abre com o token do celular:
    o app abre `...?t=<token>`, e aqui ele vira cookie (Secure, HttpOnly) e sai da URL num 302; o WebView manda o
    cookie sozinho nas próximas requisições, inclusive no WebSocket do HMR. O cookie não segue para o site."""
    from http.cookies import SimpleCookie
    from urllib.parse import parse_qsl, urlencode

    headers = dict(scope["headers"])
    biscoito = SimpleCookie()
    try:
        biscoito.load(headers.get(b"cookie", b"").decode("latin-1"))
    except Exception:  # cookie malformado de outro site no mesmo navegador: trata como sem cookie
        biscoito = SimpleCookie()
    ok = COOKIE_SITE in biscoito and secrets.compare_digest(biscoito[COOKIE_SITE].value, token())
    query = parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)
    t = next((v for k, v in query if k == "t"), "")
    if scope["type"] == "http" and t and secrets.compare_digest(t, token()):
        resto = urlencode([(k, v) for k, v in query if k != "t"])
        await send({"type": "http.response.start", "status": 302, "headers": [
            (b"location", (scope["path"] + (f"?{resto}" if resto else "")).encode("latin-1")),
            (b"set-cookie", f"{COOKIE_SITE}={token()}; Path=/; Max-Age=2592000; Secure; HttpOnly; SameSite=Lax".encode()),
            (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": b""})
        return
    if not ok:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        else:
            await send({"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
            await send({"type": "http.response.body", "body": "Abra este site pelo app Forja.".encode()})
        return
    del biscoito[COOKIE_SITE]
    resto = "; ".join(f"{k}={m.value}" for k, m in biscoito.items())
    hs = [(k, v) for k, v in scope["headers"] if k != b"cookie"] + ([(b"cookie", resto.encode("latin-1"))] if resto else [])
    await _proxy_site(porta, liberado=lambda _: True)({**scope, "headers": hs}, receive, send)


def _porteiro(app):
    """ASGI: só /api e só com o token do celular (header x-forja-token ou ?t=, para <Image> e vídeo). Host de vaga
    de site do túnel (`<id>-s<n>.`) vai para o site daquela vaga (_site_pelo_tunel)."""
    from urllib.parse import parse_qs

    from . import tunel

    async def asgi(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            porta = tunel.porta_do_site(dict(scope["headers"]).get(b"host", b"").decode("latin-1"))
            if porta:
                return await _site_pelo_tunel(scope, receive, send, porta)
        if scope["type"] == "websocket":   # a API não tem WebSocket: nada entra por aqui sem token
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            dado = headers.get(b"x-forja-token", b"").decode() or \
                parse_qs(scope.get("query_string", b"").decode()).get("t", [""])[0]
            from . import financas   # IPorte e MoneyFarm só alcançam o proxy de IA (ver main.fronteira)
            ok = secrets.compare_digest(dado, token()) or (
                scope["path"].startswith("/api/iporte/v1/") and financas.token_ok(dado))
            if not scope["path"].startswith("/api/") or not ok:
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": b'{"detail":"Token ausente ou invalido"}'})
                return
            # Pelo túnel o cloudflared conecta de localhost e a Cloudflare põe cf-ray: não é um celular na LAN.
            via = b"tunel" if b"cf-ray" in headers else b"lan"
            if scope.get("client") and via == b"lan":
                _celulares[scope["client"][0]] = time.time()
            extra = [(b"x-forja-via", via)]  # o /mobile/expose responde com o site pela LAN, não pela tailnet
            if b"x-forja-token" not in headers:  # veio por ?t=: o middleware do app confere o header
                extra.append((b"x-forja-token", dado.encode()))
            scope = {**scope, "headers": [*scope["headers"], *extra]}
        await app(scope, receive, send)
    return asgi


async def reconcilia(app, avisar: bool = True) -> None:
    """Porteiro no host que a escolha pede (_host_quer): sobe, desce, ou reabre em outra interface."""
    quer = _host_quer()
    if _lan and _lan.get("host") != quer:
        await desliga_lan()
    if quer and not _lan:
        await liga_lan(app, avisar=avisar)


TUNEL_ESPERA = 300  # s entre tentativas do túnel que falhou


async def vigia_lan(app, intervalo: float = 5.0) -> None:
    """Mantém o porteiro (rede local e/ou destino do túnel) e o cloudflared no ar conforme a aba Celular. A porta
    pode estar presa por alguns segundos quando o app reinicia na atualização (o processo antigo ainda saindo):
    uma tentativa só deixava a LAN desligada até alguém mexer, o celular perdia o PC e a pessoa gerava QR novo à
    toa (o token nem tinha mudado). O cloudflared que morrer (rede caiu feio, alguém matou) volta aqui também."""
    from . import tunel
    avisou, tunel_depois = False, 0.0
    while True:
        await reconcilia(app, avisar=not avisou)
        avisou = bool(_host_quer() and not _lan)
        if modo() == "cloudflare" and _lan and time.time() >= tunel_depois:
            try:
                await asyncio.to_thread(tunel.ligar, LAN_PORTA)   # sobe se parou, renova se precisa
            except Exception as e:
                # Sem internet, Worker fora ou limite por IP: espera TUNEL_ESPERA. Tentar a cada volta gastava o
                # limite do Worker (e as gravações diárias do KV dele) e nunca saía do 429.
                print(f"Forja: túnel Cloudflare: {e} (tento de novo em {TUNEL_ESPERA // 60} min)", flush=True)
                tunel_depois = time.time() + TUNEL_ESPERA
        await asyncio.sleep(intervalo if avisou else 30)


async def liga_lan(app, avisar: bool = True) -> None:
    """Sobe o porteiro em _host_quer() (idempotente). Porta ocupada = fica desligado e loga (o vigia tenta de novo)."""
    host = _host_quer()
    if _lan or not host:
        return
    import contextlib
    import socket
    import uvicorn
    # O socket sai daqui: com a porta ocupada o uvicorn faria sys.exit(1), e SystemExit numa task derruba
    # o backend inteiro. Sem SO_REUSEADDR: no Windows ele deixaria dois processos na mesma porta.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, LAN_PORTA))
    except OSError as e:
        sock.close()
        if avisar:
            print(f"Forja: rede local indisponível — porta {LAN_PORTA}: {e} (tentando de novo)", flush=True)
        return
    server = uvicorn.Server(uvicorn.Config(_porteiro(app), lifespan="off", log_level="warning", access_log=False,
                                           ws="websockets"))  # HMR dos sites pelas vagas do túnel
    server.capture_signals = contextlib.nullcontext  # Ctrl+C/SIGTERM são do servidor principal
    task = asyncio.get_running_loop().create_task(server.serve(sockets=[sock]))
    _lan.update(server=server, task=task, host=host)


def _proxy_site(porta: int, liberado=None):
    """ASGI: repassa tudo para localhost:<porta> — HTTP e WebSocket (o HMR do Vite) —, com o Host de
    localhost: o Vite recusa host que não conhece. Na LAN, só para o IP do celular que usou o token há pouco;
    pelo túnel quem confere é o _site_pelo_tunel (cookie), e chega aqui com `liberado` sempre verdadeiro."""
    import httpx

    alvo = f"localhost:{porta}"

    def pelo_ip(scope) -> bool:
        ip = (scope.get("client") or ("", 0))[0]
        return time.time() - _celulares.get(ip, 0) < CELULAR_VALE

    liberado = liberado or pelo_ip

    def cabecalhos(scope) -> list[tuple[str, str]]:
        fora = {"host", "connection", "upgrade", "sec-websocket-key", "sec-websocket-version",
                "sec-websocket-extensions", "sec-websocket-protocol"}
        return [(k.decode("latin-1"), v.decode("latin-1")) for k, v in scope["headers"]
                if k.decode("latin-1").lower() not in fora] + [("host", alvo)]

    async def asgi(scope, receive, send):
        if scope["type"] == "http":
            if not liberado(scope):
                await send({"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": "Abra este site pelo app Forja.".encode()})
                return
            corpo = b""
            while True:
                m = await receive()
                corpo += m.get("body", b"")
                if not m.get("more_body"):
                    break
            url = f"http://{alvo}{scope['raw_path'].decode('latin-1') if scope.get('raw_path') else scope['path']}"
            if scope.get("query_string") and "?" not in url:
                url += "?" + scope["query_string"].decode("latin-1")
            try:
                async with httpx.AsyncClient(timeout=None) as c:
                    async with c.stream(scope["method"], url, headers=cabecalhos(scope), content=corpo) as r:
                        # redirect para http://localhost:<porta>/x vira /x, que o celular resolve no proxy
                        # Sem cache: a porta do proxy (47820...) serve sites diferentes ao longo do tempo (e
                        # outra instância do Forja pode ter usado a mesma), e o WebView do celular mostrava a
                        # página velha de outro projeto em vez de pedir de novo.
                        hs = [(k, v.replace(f"http://{alvo}".encode(), b"")) for k, v in r.headers.raw
                              if k.lower() not in (b"transfer-encoding", b"connection", b"cache-control", b"etag",
                                                   b"last-modified", b"expires")] + [(b"cache-control", b"no-store")]
                        await send({"type": "http.response.start", "status": r.status_code, "headers": hs})
                        async for pedaco in r.aiter_raw():
                            await send({"type": "http.response.body", "body": pedaco, "more_body": True})
                        await send({"type": "http.response.body", "body": b""})
            except httpx.HTTPError as e:
                await send({"type": "http.response.start", "status": 502, "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": f"O site não respondeu: {e}".encode()})
        elif scope["type"] == "websocket":
            if not liberado(scope):
                await send({"type": "websocket.close", "code": 1008})
                return
            from websockets.asyncio.client import connect
            url = f"ws://{alvo}{scope['path']}" + (f"?{scope['query_string'].decode()}" if scope.get("query_string") else "")
            protocolos = [p for k, v in scope["headers"] if k == b"sec-websocket-protocol" for p in v.decode().split(", ")]
            try:
                ws = await connect(url, subprotocols=protocolos or None, additional_headers=[("Origin", f"http://{alvo}")])
            except Exception:
                await send({"type": "websocket.close", "code": 1011})
                return
            await receive()  # websocket.connect
            await send({"type": "websocket.accept", "subprotocol": ws.subprotocol})

            async def de_la():
                async for msg in ws:
                    await send({"type": "websocket.send", **({"bytes": msg} if isinstance(msg, bytes) else {"text": msg})})

            tarefa = asyncio.create_task(de_la())
            try:
                while True:
                    m = await receive()
                    if m["type"] == "websocket.disconnect":
                        break
                    await ws.send(m["bytes"] if m.get("bytes") is not None else m.get("text", ""))
            finally:
                tarefa.cancel()
                await ws.close()
    return asgi


async def lan_site(porta: int) -> str:
    """URL do site do agente (localhost:<porta>) vista da rede local: um proxy numa porta da faixa SITES_LAN,
    reaproveitado enquanto o backend vive. Sem LAN ligada ou sem IP, erro."""
    ip = lan_ip()
    if not lan_url() or not ip:
        raise RuntimeError("Rede local desligada neste PC (aba Celular)")
    if porta in _sites and not _sites[porta]["task"].done():
        return f"http://{ip}:{_sites[porta]['porta']}"
    import contextlib
    import socket
    import uvicorn
    for livre in SITES_LAN:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("0.0.0.0", livre))
            break
        except OSError:
            sock.close()
    else:
        raise RuntimeError("Sem porta livre para o site na rede local")
    server = uvicorn.Server(uvicorn.Config(_proxy_site(porta), lifespan="off", log_level="warning",
                                           access_log=False, ws="websockets"))
    server.capture_signals = contextlib.nullcontext
    task = asyncio.get_running_loop().create_task(server.serve(sockets=[sock]))
    _sites[porta] = {"porta": livre, "server": server, "task": task}
    return f"http://{ip}:{livre}"


async def desliga_lan() -> None:
    for s in _sites.values():
        s["server"].should_exit = True
    _sites.clear()
    if not _lan:
        return
    _lan["server"].should_exit = True
    await asyncio.gather(_lan["task"], return_exceptions=True)
    _lan.clear()


async def define_lan(app, ligado: bool) -> None:
    if ligado:
        _lan_file().write_text("1", encoding="utf-8")
    else:
        _lan_file().unlink(missing_ok=True)
    await reconcilia(app)


def _mensagem(ev: dict, conv_id: int, run_id: str) -> dict:
    call = ev.get("call") or {}
    corpo = {"approval_request": f"{call.get('name', 'ferramenta')} quer rodar",
             "question_request": str(ev.get("question") or "")}.get(ev["type"], "")
    # Só dados: quem desenha a notificação é o app (src/revoga.ts), com o call_id como identificador. Com
    # título, o Firebase desenhava sozinho com o app em segundo plano e perdia o `data` — e aí não havia como
    # tirar a notificação quando o pedido fosse decidido no desktop (revoga).
    return {"priority": "high", "_contentAvailable": True,
            "data": {"forja": "mostra", "titulo": AVISA[ev["type"]], "texto": corpo[:180] or "Toque para abrir a conversa",
                     "conv_id": conv_id, "run_id": run_id, "call_id": call.get("id")}}


async def _enviar(msgs: list[dict]) -> None:
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            await c.post(EXPO_PUSH, json=msgs)
    except httpx.HTTPError as e:  # ponytail: sem fila/retry; push perdido não trava o run
        print(f"Forja: push para o celular falhou: {e}", flush=True)


def revoga(call_ids: list[str]) -> None:
    """Push só de dados (sem título, não aparece): o app, até fechado, tira as notificações desses pedidos."""
    if not call_ids or not (alvos := devices()):
        return
    msg = {"data": {"forja": "revoga", "call_ids": call_ids}, "priority": "high", "_contentAvailable": True}
    task = asyncio.get_running_loop().create_task(_enviar([{**msg, "to": t} for t in alvos]))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def avisa(titulo: str, texto: str, conv_id: int | None = None) -> None:
    """Push avulso (fora de um run), no mesmo formato só de dados que o app desenha. Síncrono: quem chama
    está numa thread (o board automático, E15-C)."""
    if not (alvos := devices()):
        return
    msg = {"priority": "high", "_contentAvailable": True,
           "data": {"forja": "mostra", "titulo": titulo[:80], "texto": texto[:180], "conv_id": conv_id}}
    try:
        httpx.post(EXPO_PUSH, json=[{**msg, "to": t} for t in alvos], timeout=10)
    except httpx.HTTPError as e:  # ponytail: sem retry, como o _enviar
        print(f"Forja: push para o celular falhou: {e}", flush=True)


# O mesmo aviso de "terminou" que o PC mostra (App.tsx, vigia da atividade): lote de imagem e de vídeo sem o
# prompt (o título da conversa é o prompt), comparação e design com o título da conversa.
FIM = {"imagem": ("Lote de imagens concluído", "As imagens estão prontas."),
       "video": ("Geração de vídeo concluída", "O vídeo está pronto."),
       "comparar": ("Comparação terminou", None), "design": ("Design terminou", None)}


def avisa_fim(conv_id: int, erro: bool = False) -> None:
    """Push de fim de lote, ampliação, comparação ou design. Em thread: quem chama pode estar no laço de eventos
    (comparação, design) e o `avisa` é síncrono. Cancelado não avisa: foi a pessoa que parou."""
    if not devices():
        return
    from . import db
    with db.session() as s:
        c = s.get(db.Conversation, conv_id)
        kind, titulo_conv = (c.kind, c.title) if c else ("", "")
    if kind not in FIM:
        return
    titulo, texto = FIM[kind]
    if erro:
        titulo, texto = titulo.replace("concluído", "com erro").replace("concluída", "com erro").replace("terminou", "deu erro"), \
            "Toque para ver o que aconteceu."
    threading.Thread(target=avisa, args=(titulo, texto or titulo_conv or "Toque para abrir", conv_id), daemon=True).start()


def notify(ev: dict, conv_id: int, run_id: str, maestro: bool = False) -> None:
    """Chamado a cada evento publicado; só age nos de AVISA e com aparelho registrado. No Maestro são só estes:
    o fim da execução dele e o que espera você (aprovação dele ou de um Worker, plano, pergunta)."""
    if ev.get("type") not in AVISA or not (alvos := devices()):
        return
    msg = _mensagem(ev, conv_id, run_id)
    if maestro and ev["type"] == "done":
        msg["data"]["titulo"] = "Maestro terminou"
    elif maestro and ev.get("parent"):
        msg["data"]["titulo"] = "Worker pede aprovação"
    task = asyncio.get_running_loop().create_task(_enviar([{**msg, "to": t} for t in alvos]))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
