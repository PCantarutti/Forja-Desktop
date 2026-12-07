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
        if url.endswith("/site"):
            r["sites"] = sorted({*r["sites"], json["n"]})
            return httpx.Response(200, json={"url": f"https://{json['id']}-s{json['n']}.exemplo.com", "sites": r["sites"]})
        if self.convite and json.get("convite") != self.convite:
            return httpx.Response(403, json={"erro": "convite"})
        r = self.reg.setdefault(json["id"], {"segredo": json["segredo"], "sites": [1]})
        r["porta"] = json["porta"]
        return httpx.Response(200, json={"url": f"https://{json['id']}.exemplo.com", "tunnel_token": f"tok-{json['id']}",
                                         "sites": r["sites"]})


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    w = Worker()
    monkeypatch.setattr(tunel.httpx, "post", lambda url, **kw: w("POST", url, **kw))
    monkeypatch.setattr(tunel.httpx, "request", lambda metodo, url, **kw: w(metodo, url, **kw))
    w.dns = []   # vagas cujo DNS o site() esperou (sem rede de verdade no teste)
    monkeypatch.setattr(tunel, "_espera_dns", lambda host, limite=30: w.dns.append(host))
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


def test_vagas_de_site_reaproveitam_endereco(worker, monkeypatch):
    """Site que parou libera a vaga: o próximo site usa o mesmo endereço (já propagado), sem pedir vaga nova."""
    d = tunel.registrar(47811)
    monkeypatch.setattr(tunel, "_vagas", {})
    monkeypatch.setattr(tunel, "_uso", {})
    vivos = {5173}
    monkeypatch.setattr(tunel, "_vivo", lambda porta: porta in vivos)
    s1 = f"https://{d['id']}-s1.exemplo.com"
    assert tunel.site(5173) == s1                       # a s1 já veio no registro: nada no Worker
    assert tunel.site(5173) == s1                       # o mesmo site de novo: mesma vaga
    assert not any(c[1] == "site" for c in worker.chamadas)
    vivos.add(3000)
    assert tunel.site(3000) == f"https://{d['id']}-s2.exemplo.com"   # dois sites ao mesmo tempo: vaga nova
    assert tunel.estado()["sites"] == [1, 2]
    vivos.discard(5173)                                 # a conversa acabou e o site da s1 parou
    assert tunel.site(8080) == s1                       # o site novo herda a s1
    assert tunel.porta_do_site(f"{d['id']}-s1.exemplo.com") == 8080
    assert tunel.porta_do_site(f"{d['id']}-s3.exemplo.com") is None
    assert tunel.porta_do_site(f"{d['id']}.exemplo.com") is None
    assert sum(c[1] == "site" for c in worker.chamadas) == 1


def test_todas_as_vagas_vivas_toma_a_mais_antiga(worker, monkeypatch):
    tunel.registrar(47811)
    monkeypatch.setattr(tunel, "_vagas", {})
    monkeypatch.setattr(tunel, "_uso", {})
    monkeypatch.setattr(tunel, "_vivo", lambda porta: True)
    urls = [tunel.site(p) for p in range(4000, 4000 + tunel.LIMITE_SITES)]
    assert len(set(urls)) == tunel.LIMITE_SITES
    assert tunel.site(9999) == urls[0]                  # sem vaga livre: a usada há mais tempo


def test_site_pelo_tunel_troca_token_por_cookie(monkeypatch):
    monkeypatch.setattr(mobile, "token", lambda: "tk")
    monkeypatch.setattr(tunel, "_vagas", {1: 5173})
    repassados = []

    def proxy(porta, liberado=None):
        async def asgi(scope, receive, send):
            repassados.append((porta, dict(scope["headers"]).get(b"cookie")))
            await send({"type": "http.response.start", "status": 200, "headers": []})
        return asgi
    monkeypatch.setattr(mobile, "_proxy_site", proxy)

    async def app(scope, receive, send):
        raise AssertionError("vaga de site não pode chegar na API")

    async def pede(headers, query=b"", tipo="http"):
        saida = []

        async def send(m):
            saida.append(m)
        await mobile._porteiro(app)({"type": tipo, "path": "/pagina", "query_string": query,
                                     "headers": [(b"host", b"abcdefghijkl-s1.exemplo.com"), *headers]}, None, send)
        return saida[0]

    async def roteiro():
        assert (await pede([]))["status"] == 403                             # sem token
        assert (await pede([], b"t=errado"))["status"] == 403
        r = await pede([], b"t=tk&x=1")                                      # token na URL: vira cookie
        hs = dict(r["headers"])
        assert r["status"] == 302 and hs[b"location"] == b"/pagina?x=1"
        assert b"forja_site=tk" in hs[b"set-cookie"] and b"HttpOnly" in hs[b"set-cookie"]
        r = await pede([(b"cookie", b"tema=escuro; forja_site=tk")])         # com o cookie: repassa sem ele
        assert r["status"] == 200 and repassados == [(5173, b"tema=escuro")]
        assert (await pede([(b"cookie", b"forja_site=outro")], tipo="websocket"))["type"] == "websocket.close"
    asyncio.run(roteiro())


def test_renovacao_falhando_sobe_com_o_token_que_ja_tem(worker, monkeypatch):
    """Worker fora (ou 429) na renovação: o túnel sobe com o token guardado e o erro vai para o vigia esperar."""
    tunel.registrar(47811)
    subiu = []
    monkeypatch.setattr(tunel, "_sobe", lambda d: subiu.append(d["token"]))
    monkeypatch.setattr(tunel, "rodando", lambda: bool(subiu))

    def fora(porta, convite=""):
        raise RuntimeError("Muitas tentativas")
    monkeypatch.setattr(tunel, "registrar", fora)
    with pytest.raises(RuntimeError):
        tunel.ligar(47812)                         # porta mudou: precisa renovar, e a renovação falha
    assert len(subiu) == 1 and subiu[0].startswith("tok-")


def test_desinstalar_apaga_o_tunel_e_volta_para_rede_local(worker, monkeypatch):
    tunel.registrar(47811)
    (config.DATA_DIR / "mobile_acesso").write_text("cloudflare", encoding="utf-8")
    tunel.desinstalar()
    assert not worker.reg and tunel.estado() == {}
    assert (config.DATA_DIR / "mobile_acesso").read_text(encoding="utf-8") == "local"


def test_desinstalar_sem_internet_nao_trava_o_desinstalador(worker, monkeypatch):
    tunel.registrar(47811)

    def fora(*a, **kw):
        raise httpx.ConnectError("sem rede")
    monkeypatch.setattr(tunel.httpx, "request", fora)
    tunel.desinstalar()                                  # não levanta: a faxina do Worker cobre


def test_subir_o_cloudflared_renova_o_registro(worker, monkeypatch):
    """Ao abrir o Forja (cloudflared parado) o registro é renovado: é o que recria o túnel que a faxina apagou."""
    tunel.registrar(47811)
    monkeypatch.setattr(tunel, "_renovado_em", 0.0)
    monkeypatch.setattr(tunel, "_sobe", lambda d: None)
    monkeypatch.setattr(tunel, "rodando", lambda: False)
    antes = len(worker.chamadas)
    tunel.ligar(47811)
    assert len(worker.chamadas) == antes + 1
    tunel.ligar(47811)                                   # renovou há menos de 60 s: não repete
    assert len(worker.chamadas) == antes + 1


def test_so_vaga_nova_espera_o_dns(worker, monkeypatch):
    """Celular que pergunta o nome antes de ele existir guarda o "não existe" por 30 min: a vaga nova só sai depois
    que o DNS responde. Reaproveitar uma vaga já criada não espera nada."""
    d = tunel.registrar(47811)
    monkeypatch.setattr(tunel, "_vagas", {})
    monkeypatch.setattr(tunel, "_uso", {})
    monkeypatch.setattr(tunel, "_vivo", lambda porta: porta is not None)
    tunel.site(5173)                                    # s1 já existia (veio no registro)
    assert worker.dns == []
    tunel.site(3000)                                    # s2 é nova
    assert worker.dns == [f"{d['id']}-s2.exemplo.com"]
