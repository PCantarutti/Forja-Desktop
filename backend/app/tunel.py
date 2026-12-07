"""Cloudflare Tunnel: o celular alcança o PC pela internet sem VPN e sem abrir porta.

Por que: a maioria das conexões de casa no Brasil fica atrás de CGNAT, então port forwarding não funciona. O
`cloudflared` roda aqui como processo filho e abre a conexão de SAÍDA até a Cloudflare, que publica
`https://<id>.<dominio>` e entrega cada requisição ao porteiro do celular (`mobile._porteiro`, em
localhost:LAN_PORTA): só `/api`, com o token do celular exigido em toda requisição. A Cloudflare termina o TLS,
então o token não trafega aberto na internet.

Sites do agente (`serve_start`, `npm run dev`) saem por VAGAS: `https://<id>-s<n>.<dominio>`, n de 1 a
LIMITE_SITES. O túnel entrega tudo ao porteiro, que reconhece o Host de uma vaga e repassa ao localhost:<porta>
daquele site (mobile._site_pelo_tunel), com o token do celular num cookie. A vaga é por instalação e não por
site: um site novo reaproveita a vaga de um que parou, e o endereço já está propagado no DNS (subdomínio novo dá
530 "Origin DNS error" por 2–3 minutos). A s1 nasce com o registro; as outras só quando há sites ao mesmo tempo.

Fluxo de registro (uma vez por instalação):
  1. Na 1ª ativação geramos `id` (12 [a-z0-9], vira o subdomínio) e `segredo` (64 hex, prova de dono do id).
  2. `POST <TUNEL_WORKER>/registrar {id, segredo, porta, convite?}`. O Worker (servicos/tunel-worker) é quem tem
     o token da API da conta Cloudflare; ele cria o túnel + CNAME e devolve `{url, tunnel_token}`. O app nunca
     vê o token da conta, só o do próprio túnel.
  3. Guardamos tudo em DATA_DIR/tunel.json, com segredo e token do túnel cifrados (DPAPI, `segredo.cifrar`).
  4. `cloudflared tunnel run` com o token em TUNNEL_TOKEN (variável de ambiente, e não argumento: argumento
     aparece na lista de processos).
Registrar de novo é idempotente (mesmo id+segredo = mesmo túnel); fazemos isso quando a porta do porteiro muda.
"Remover túnel" chama `DELETE /registro` e apaga o arquivo: a próxima ativação ganha outro id e outro endereço.

Binário: baixado na 1ª ativação (não empacotado). São ~55 MB que entrariam em todo instalador para um recurso
opcional; a versão é fixa e o SHA-256 conferido antes de usar, então o download não traz nada além do que foi
revisado aqui. Fora do Windows usamos o `cloudflared` do PATH (Docker/Linux: o usuário instala).

Limites: o SSE leva comentário de keep-alive (main._sse) porque a Cloudflare corta conexão ociosa por volta de
100 s; com as LIMITE_SITES vagas ocupadas por sites vivos, o próximo toma a vaga usada há mais tempo.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

import httpx

from . import config, segredo

# Endereço do Worker de provisionamento (README em servicos/tunel-worker). FORJA_TUNEL_WORKER troca em dev/teste.
TUNEL_WORKER = (os.getenv("FORJA_TUNEL_WORKER") or "https://forja-tunel.druve.com.br").rstrip("/")
# Versão com mais de duas semanas de publicada ao ser fixada; trocar os dois juntos.
CLOUDFLARED_VERSAO = "2026.11.1"
CLOUDFLARED_SHA256 = "341deda3db5ec498a0482254d6c38c0b7cf01a30c37bb5dd95d2216d08955e35"
CLOUDFLARED_URL = ("https://github.com/cloudflare/cloudflared/releases/download/"
                   f"{CLOUDFLARED_VERSAO}/cloudflared-windows-amd64.exe")

LIMITE_SITES = 5   # o mesmo LIMITE_SITES do Worker (wrangler.toml)

_proc: subprocess.Popen | None = None
# Vaga -> porta do site que ela mostra agora, e quando foi aberta pela última vez. Em memória: depois de reiniciar,
# o celular pede o site de novo (/mobile/expose) e a vaga volta a apontar para ele.
_vagas: dict[int, int] = {}
_uso: dict[int, float] = {}
_renovado_em = 0.0   # último registrar() que deu certo nesta execução
# O vigia (mobile.vigia_lan) e a troca de modo chamam ligar() em threads: sem trava subiam dois cloudflared.
_trava = threading.RLock()


class PrecisaConvite(RuntimeError):
    """O Worker exige código de convite e o que temos (nenhum ou errado) não serve."""


def _arquivo():
    return config.DATA_DIR / "tunel.json"


def estado() -> dict:
    """{id, segredo, url, token, porta, convite, sites} com os segredos já decifrados; {} sem registro."""
    try:
        d = json.loads(_arquivo().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {**d, "segredo": segredo.decifrar(d.get("segredo", "")), "token": segredo.decifrar(d.get("token", ""))}


def _grava(d: dict) -> None:
    _arquivo().write_text(json.dumps({**d, "segredo": segredo.cifrar(d.get("segredo", "")),
                                      "token": segredo.cifrar(d.get("token", ""))}), encoding="utf-8")


def url() -> str | None:
    return estado().get("url") or None


def registrar(porta: int, convite: str = "") -> dict:
    """Registra (ou confirma) esta instalação no Worker e guarda o token do túnel. Bloqueante: chamar em thread."""
    d = estado()
    if not d.get("id") or not d.get("segredo"):
        if segredo.falhou:   # tunel.json de outra conta do Windows: não gerar id novo por cima sem perceber
            raise RuntimeError("Não deu para abrir o registro do túnel nesta conta do Windows")
        alfabeto = "abcdefghijklmnopqrstuvwxyz0123456789"
        d = {"id": "".join(secrets.choice(alfabeto) for _ in range(12)), "segredo": secrets.token_hex(32)}
    convite = convite or d.get("convite", "")
    try:
        r = httpx.post(f"{TUNEL_WORKER}/registrar", timeout=30,
                       json={"id": d["id"], "segredo": d["segredo"], "porta": porta, "convite": convite})
    except httpx.HTTPError as e:
        raise RuntimeError(f"Serviço de túnel fora do ar: {e}") from e
    corpo = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code == 403 and corpo.get("erro") == "convite":
        raise PrecisaConvite("Código de convite necessário" if not convite else "Código de convite errado")
    if r.status_code != 200:
        raise RuntimeError(corpo.get("erro") or f"Serviço de túnel respondeu HTTP {r.status_code}")
    d.update(url=corpo["url"], token=corpo["tunnel_token"], porta=porta, convite=convite, sites=corpo.get("sites") or [])
    _grava(d)
    global _renovado_em
    _renovado_em = time.time()
    return d


def _vivo(porta: int | None) -> bool:
    """Alguém escuta em localhost:<porta> (IPv4 ou IPv6: o Vite escuta só em [::1])."""
    if not porta:
        return False
    try:
        socket.create_connection(("localhost", porta), timeout=0.3).close()
        return True
    except OSError:
        return False


def _url_vaga(d: dict, n: int) -> str:
    return d["url"].replace(f"://{d['id']}.", f"://{d['id']}-s{n}.", 1)


def site(porta: int) -> str:
    """Endereço público do site em localhost:<porta>. Ordem: a vaga que já mostra essa porta; uma vaga criada cujo
    site parou (o reaproveitamento: endereço já propagado); uma vaga nova no Worker; a usada há mais tempo."""
    with _trava:
        d = estado()
        if not d.get("token"):
            raise RuntimeError("Túnel não registrado")
        criadas = d.get("sites") or []
        n = next((v for v, p in _vagas.items() if p == porta), None)
        if n is None:
            n = next((v for v in criadas if not _vivo(_vagas.get(v))), None)
        if n is None and len(criadas) < LIMITE_SITES:
            n = next(v for v in range(1, LIMITE_SITES + 1) if v not in criadas)
            try:
                r = httpx.post(f"{TUNEL_WORKER}/site", timeout=30, json={"id": d["id"], "segredo": d["segredo"], "n": n})
            except httpx.HTTPError as e:
                raise RuntimeError(f"Serviço de túnel fora do ar: {e}") from e
            corpo = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            if r.status_code != 200:
                raise RuntimeError(corpo.get("erro") or f"Serviço de túnel respondeu HTTP {r.status_code}")
            d["sites"] = corpo["sites"]
            _grava(d)
            _espera_dns(_url_vaga(d, n).split("://", 1)[1])
        if n is None:
            n = min(criadas, key=lambda v: _uso.get(v, 0))
        _vagas[n], _uso[n] = porta, time.time()
        return _url_vaga(d, n)


def _consulta_a(host: str, servidor: str) -> bool:
    """Pergunta o registro A de `host` direto a `servidor` (UDP 53, sem cache no caminho). True se respondeu."""
    import struct
    q = struct.pack(">HHHHHH", 0x4652, 0, 1, 0, 0, 0) + b"".join(
        bytes([len(p)]) + p.encode() for p in host.split(".")) + b"\0" + struct.pack(">HH", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(2)
        s.sendto(q, (servidor, 53))
        r = s.recv(1500)
    return (r[3] & 0xF) == 0 and struct.unpack(">H", r[6:8])[0] > 0   # NOERROR com resposta


def _espera_dns(host: str, limite: float = 30) -> None:
    """Segura a vaga nova até os servidores autoritativos do domínio responderem por ela. Se o celular pergunta
    antes, o resolvedor dele (ou o da operadora) guarda o "não existe" pelo TTL negativo do domínio (30 min no
    druve.com.br) e o site fica dando ERR_NAME_NOT_RESOLVED. Pergunta ao autoritativo, nunca a um resolvedor
    público, que guardaria o "não existe" do mesmo jeito. Sem conseguir conferir (sem rede, UDP bloqueado), segue."""
    dominio = host.split(".", 1)[1]
    try:
        r = httpx.get("https://cloudflare-dns.com/dns-query", params={"name": dominio, "type": "NS"},
                      headers={"accept": "application/dns-json"}, timeout=10).json()
        servidores = [socket.gethostbyname(a["data"].rstrip(".")) for a in r.get("Answer", []) if a.get("type") == 2]
    except (httpx.HTTPError, OSError, ValueError):
        return
    fim = time.time() + limite
    while servidores and time.time() < fim:
        try:
            if all(_consulta_a(host, ip) for ip in servidores):
                time.sleep(2)   # folga: os autoritativos são uma frota anycast, não só os dois IPs consultados
                return
        except OSError:
            pass
        time.sleep(1.5)


_HOST_VAGA = re.compile(r"^[a-z0-9]{12}-s(\d+)\.")


def porta_do_site(host: str) -> int | None:
    """Porta do site para o Host de uma vaga (`<id>-s<n>.<dominio>`); None se o Host não é de vaga aberta aqui."""
    m = _HOST_VAGA.match(host)
    return _vagas.get(int(m.group(1))) if m else None


def remover() -> None:
    """Apaga o túnel na Cloudflare (via Worker) e o registro local. Sem registro, nada a fazer."""
    parar()
    d = estado()
    if d.get("id") and d.get("segredo"):
        try:
            r = httpx.request("DELETE", f"{TUNEL_WORKER}/registro", timeout=30,
                              json={"id": d["id"], "segredo": d["segredo"]})
        except httpx.HTTPError as e:
            raise RuntimeError(f"Serviço de túnel fora do ar: {e}") from e
        if r.status_code != 200:
            raise RuntimeError((r.json() if r.content else {}).get("erro") or f"HTTP {r.status_code}")
    _arquivo().unlink(missing_ok=True)
    _vagas.clear()


def binario() -> str:
    """Caminho do cloudflared; no Windows baixa a versão fixa na 1ª vez e confere o SHA-256."""
    if sys.platform != "win32":
        if exe := shutil.which("cloudflared"):
            return exe
        raise RuntimeError("cloudflared não encontrado no PATH")
    alvo = config.DATA_DIR / "bin" / f"cloudflared-{CLOUDFLARED_VERSAO}.exe"
    if alvo.exists():
        return str(alvo)
    alvo.parent.mkdir(parents=True, exist_ok=True)
    parcial = alvo.with_suffix(".part")
    h = hashlib.sha256()
    try:
        with httpx.stream("GET", CLOUDFLARED_URL, follow_redirects=True, timeout=60) as r, open(parcial, "wb") as f:
            r.raise_for_status()
            for pedaco in r.iter_bytes():
                h.update(pedaco)
                f.write(pedaco)
    except httpx.HTTPError as e:
        parcial.unlink(missing_ok=True)
        raise RuntimeError(f"Não deu para baixar o cloudflared: {e}") from e
    if h.hexdigest() != CLOUDFLARED_SHA256:
        parcial.unlink(missing_ok=True)
        raise RuntimeError("cloudflared baixado não confere com o SHA-256 esperado")
    parcial.replace(alvo)
    return str(alvo)


def rodando() -> bool:
    return _proc is not None and _proc.poll() is None


def ligar(porta: int) -> None:
    """Deixa o túnel em dia (idempotente): renova o registro sempre que vai subir o cloudflared (ao abrir o Forja,
    ou porque ele caiu) e quando a porta mudou ou o registro é de antes das vagas; depois sobe o cloudflared se está
    parado. Renovar a cada subida é o que traz de volta a instalação que a faxina do Worker apagou (60 dias sem
    conexão): o mesmo id ganha túnel novo e o mesmo endereço. Renovar não derruba nada (o ingress é configuração
    remota, o cloudflared pega sozinho). Se a renovação falha e já há token, o túnel sobe com ele e o erro sobe
    depois, para o vigia tentar de novo mais tarde. Bloqueante."""
    with _trava:
        d, erro = estado(), None
        vai_subir = not rodando() and time.time() - _renovado_em > 60   # define_modo acabou de registrar: não repete
        if not d.get("token") or d.get("porta") != porta or "sites" not in d or vai_subir:
            try:
                d = registrar(porta)
            except RuntimeError as e:
                if not d.get("token"):
                    raise
                erro = e
        if not rodando():
            _sobe(d)
        if erro:
            raise erro


def _sobe(d: dict) -> None:
    global _proc
    exe = binario()
    log = config.DATA_DIR / "logs" / "cloudflared.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "ab") as saida:   # o filho herda o handle; o nosso pode fechar
        _proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "run"], stdout=saida, stderr=saida,
                                 stdin=subprocess.DEVNULL, env={**os.environ, "TUNNEL_TOKEN": d["token"]},
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def parar() -> None:
    global _proc
    with _trava:
        if _proc and _proc.poll() is None:
            _proc.terminate()
            try:
                _proc.wait(10)
            except subprocess.TimeoutExpired:
                _proc.kill()
        _proc = None


def desinstalar() -> None:
    """Chamado pelo desinstalador (installer/installer.nsh, customRemoveFiles), não na atualização: apaga o túnel na
    Cloudflare e põe o modo do celular em "só rede local" (os dados do Forja ficam, e uma reinstalação não deve
    subir tentando um túnel que não existe). Sem internet, desiste calado: a faxina do Worker apaga em 60 dias."""
    try:
        remover()
        print("Forja: túnel removido", flush=True)
    except (RuntimeError, OSError) as e:
        print(f"Forja: túnel não removido ({e}); o serviço apaga sozinho depois de 60 dias sem conexão", flush=True)
    modo = config.DATA_DIR / "mobile_acesso"
    if modo.exists() and modo.read_text(encoding="utf-8").strip() == "cloudflare":
        modo.write_text("local", encoding="utf-8")


if __name__ == "__main__" and sys.argv[1:] == ["desinstalar"]:   # python -m app.tunel desinstalar
    desinstalar()
