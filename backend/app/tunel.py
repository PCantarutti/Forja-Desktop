"""Cloudflare Tunnel: o celular alcança o PC pela internet sem VPN e sem abrir porta.

Por que: a maioria das conexões de casa no Brasil fica atrás de CGNAT, então port forwarding não funciona. O
`cloudflared` roda aqui como processo filho e abre a conexão de SAÍDA até a Cloudflare, que publica
`https://<id>.<dominio>` e entrega cada requisição ao porteiro do celular (`mobile._porteiro`, em
localhost:LAN_PORTA): só `/api`, com o token do celular exigido em toda requisição. A Cloudflare termina o TLS,
então o token não trafega aberto na internet.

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

Limites: sites que o agente sobe (`serve_start`) não saem pelo túnel (um hostname só, apontado ao porteiro);
o SSE leva comentário de keep-alive (main._sse) porque a Cloudflare corta conexão ociosa por volta de 100 s.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading

import httpx

from . import config, segredo

# Endereço do Worker de provisionamento (README em servicos/tunel-worker). FORJA_TUNEL_WORKER troca em dev/teste.
TUNEL_WORKER = (os.getenv("FORJA_TUNEL_WORKER") or "https://forja-tunel.forja-tunel.workers.dev").rstrip("/")
# Versão com mais de duas semanas de publicada ao ser fixada; trocar os dois juntos.
CLOUDFLARED_VERSAO = "2026.11.1"
CLOUDFLARED_SHA256 = "341deda3db5ec498a0482254d6c38c0b7cf01a30c37bb5dd95d2216d08955e35"
CLOUDFLARED_URL = ("https://github.com/cloudflare/cloudflared/releases/download/"
                   f"{CLOUDFLARED_VERSAO}/cloudflared-windows-amd64.exe")

_proc: subprocess.Popen | None = None
# O vigia (mobile.vigia_lan) e a troca de modo chamam ligar() em threads: sem trava subiam dois cloudflared.
_trava = threading.RLock()


class PrecisaConvite(RuntimeError):
    """O Worker exige código de convite e o que temos (nenhum ou errado) não serve."""


def _arquivo():
    return config.DATA_DIR / "tunel.json"


def estado() -> dict:
    """{id, segredo, url, token, porta, convite} com os segredos já decifrados; {} sem registro."""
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
    d.update(url=corpo["url"], token=corpo["tunnel_token"], porta=porta, convite=convite)
    _grava(d)
    return d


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
    """Sobe o cloudflared (idempotente). Registra antes se ainda não há token ou se a porta mudou. Bloqueante."""
    with _trava:
        if rodando():
            return
        _sobe(porta)


def _sobe(porta: int) -> None:
    global _proc
    d = estado()
    if not d.get("token") or d.get("porta") != porta:
        d = registrar(porta)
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
