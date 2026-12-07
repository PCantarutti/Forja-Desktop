"""Cloudflare Tunnel: registro no Worker (falso), modo de acesso decidindo o `url`, porteiro marcando a via, pulso
no SSE. Nada de rede nem cloudflared de verdade."""
import asyncio

import httpx
import pytest

from app import config, main, mobile, tunel


class Worker:
    """Worker de provisionamento em memória, com as regras do servicos/tunel-worker (id → hash do segredo)."""

    def __init__(self, convite=""):
        self.reg, self.convite, self.chamadas = {}, convite, []

    def __call__(self, metodo, url, json=None, **_):
        self.chamadas.append((metodo, url.rsplit("/", 1)[-1], json))
        r = self.reg.get(json["id"])
        if r and r["segredo"] != json["segredo"]:
            return httpx.Response(403, json={"erro": "Segredo não confere"})
        if metodo == "DELETE":
            self.reg.pop(json["id"], None)
            return httpx.Response(200, json={"ok": True})
        if self.convite and json.get("convite") != self.convite:
            return httpx.Response(403, json={"erro": "convite"})
        self.reg.setdefault(json["id"], {"segredo": json["segredo"], "porta": json["porta"]})["porta"] = json["porta"]
        return httpx.Response(200, json={"url": f"https://{json['id']}.exemplo.com", "tunnel_token": f"tok-{json['id']}"})


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    w = Worker()
    monkeypatch.setattr(tunel.httpx, "post", lambda url, **kw: w("POST", url, **kw))
    monkeypatch.setattr(tunel.httpx, "request", lambda metodo, url, **kw: w(metodo, url, **kw))
    return w


def test_registro_e_idempotente_e_guarda_cifrado(worker):
    a = tunel.registrar(47811)
    b = tunel.registrar(47811)
    assert a["id"] == b["id"] and a["url"] == b["url"] == f"https://{a['id']}.exemplo.com"
    assert len(worker.reg) == 1 and len(a["id"]) == 12 and len(a["segredo"]) == 64
    assert tunel.estado()["token"] == f"tok-{a['id']}"
    guardado = (config.DATA_DIR / "tunel.json").read_text()
    if mobile.segredo._dpapi:   # no Windows o segredo e o token não ficam em claro no disco
        assert a["segredo"] not in guardado and "tok-" not in guardado


def test_convite_exigido_e_lembrado(worker):
    worker.convite = "abc"
    with pytest.raises(tunel.PrecisaConvite):
        tunel.registrar(47811)
    tunel.registrar(47811, "abc")
    tunel.registrar(47812)   # reregistro (porta mudou) usa o convite guardado
    assert worker.chamadas[-1][2]["porta"] == 47812 and worker.chamadas[-1][2]["convite"] == "abc"


def test_remover_apaga_no_worker_e_local(worker):
    d = tunel.registrar(47811)
    tunel.remover()
    assert not worker.reg and tunel.estado() == {}
    assert tunel.registrar(47811)["id"] != d["id"]   # nova ativação = novo subdomínio


def test_modo_decide_o_url(worker, monkeypatch):
    monkeypatch.setattr(mobile, "tailnet_url", lambda: "https://pc.tail.ts.net")
    assert mobile.modo() == "tailscale" and mobile.url_remota() == "https://pc.tail.ts.net"
    monkeypatch.setattr(tunel, "ligar", lambda porta: None)
    monkeypatch.setattr(tunel, "parar", lambda: None)

    async def roteiro():
        await mobile.define_modo(None, "cloudflare")
        assert mobile.url_remota() == tunel.url() and mobile.carimbo_acesso() == f"cloudflare|{tunel.url()}"
        assert mobile._lan["host"] == "127.0.0.1"   # só túnel: porteiro fechado para a LAN
        assert mobile.lan_url() is None
        await mobile.define_modo(None, "local")
        assert mobile.url_remota() is None and not mobile._lan
        with pytest.raises(ValueError):
            await mobile.define_modo(None, "koyeb")   # lugar reservado, ainda não existe

    monkeypatch.setattr(mobile, "_lan", {})
    monkeypatch.setattr(mobile, "liga_lan", _liga_falso)
    monkeypatch.setattr(mobile, "desliga_lan", _desliga_falso)
    asyncio.run(roteiro())


async def _liga_falso(app, avisar=True):
    mobile._lan.update(host=mobile._host_quer())


async def _desliga_falso():
    mobile._lan.clear()


def test_convite_errado_nao_muda_o_modo(worker):
    worker.convite = "abc"
    with pytest.raises(tunel.PrecisaConvite):
        asyncio.run(mobile.define_modo(None, "cloudflare", "errado"))
    assert mobile.modo() == "tailscale"


def test_porteiro_marca_via_tunel(monkeypatch):
    monkeypatch.setattr(mobile, "token", lambda: "t")
    vistos = []

    async def app(scope, receive, send):
        vistos.append(dict(scope["headers"])[b"x-forja-via"])

    async def roteiro():
        p = mobile._porteiro(app)
        base = {"type": "http", "path": "/api/x", "query_string": b"", "client": ("127.0.0.1", 1)}
        await p({**base, "headers": [(b"x-forja-token", b"t"), (b"cf-ray", b"1")]}, None, None)
        await p({**base, "headers": [(b"x-forja-token", b"t")], "client": ("192.168.0.9", 1)}, None, None)
    monkeypatch.setattr(mobile, "_celulares", {})
    asyncio.run(roteiro())
    assert vistos == [b"tunel", b"lan"] and list(mobile._celulares) == ["192.168.0.9"]


def test_pulso_no_sse_ocioso_sem_perder_evento():
    async def lento():
        await asyncio.sleep(0.25)
        yield "a"
        yield "b"

    async def roteiro():
        return [ev async for ev in main.com_pulso(lento(), intervalo=0.1)]
    saida = asyncio.run(roteiro())
    assert saida[-2:] == ["a", "b"] and saida.count(None) >= 2
