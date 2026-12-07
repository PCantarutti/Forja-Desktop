"""Página que não abriu: o motivo certo em vez de "o servidor está de pé?" para tudo. Chromium de verdade."""
import asyncio
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app import browser

PAGINAS = {
    "/laco": b"<!doctype html><script>while(true){}</script><p>nunca</p>",
    # script externo que nunca responde: segura o DOMContentLoaded com o JavaScript da página livre
    "/espera": b"<!doctype html><script src='/lento.js'></script><p>oi</p>",
}


class Servidor(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/lento.js":
            threading.Event().wait(30)
            return
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.end_headers()
        self.wfile.write(PAGINAS.get(self.path, b"ok"))

    def log_message(self, *a):
        pass


@pytest.fixture
def servidor():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Servidor)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_motivo_de_cada_falha(servidor, monkeypatch):
    pw = pytest.importorskip("playwright.async_api")
    portatil = Path(__file__).resolve().parents[2] / "resources" / "ms-playwright"
    if portatil.exists():
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(portatil))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        porta_fechada = s.getsockname()[1]
    monkeypatch.setattr(browser, "NAV_TIMEOUT", 3000)
    sessao = browser.Session.__new__(browser.Session)   # _goto não usa o estado da sessão

    async def motivo(page, url):
        with pytest.raises(browser.ToolError) as e:
            await sessao._goto(page, url)
        return str(e.value)

    async def roteiro():
        async with pw.async_playwright() as p:
            try:
                b = await p.chromium.launch()
            except Exception as e:
                pytest.skip(f"Chromium do Playwright indisponível: {e}")
            pg = await b.new_page()
            laco = await motivo(pg, f"{servidor}/laco")
            assert "ocupando a página sem parar" in laco and "Feche esta aba" in laco
            assert "infinito" not in laco   # só o que foi medido: não dá para provar que um laço é infinito
            pg2 = await b.new_page()
            espera = await motivo(pg2, f"{servidor}/espera")
            assert "espera algum recurso" in espera
            fechado = await motivo(await b.new_page(), f"http://127.0.0.1:{porta_fechada}/")
            assert "não respondeu" in fechado
            await b.close()
    asyncio.run(roteiro())
    assert os.environ  # mantém o monkeypatch do ambiente vivo até o fim
