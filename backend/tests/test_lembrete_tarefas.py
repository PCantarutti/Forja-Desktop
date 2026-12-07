"""Lembrete da lista de tarefas: pedido com vários passos que altera algo e não criou lista recebe um aviso
(como o do TodoWrite no Claude Code); pedido só de leitura ou com lista não."""
import asyncio

from app import agent, db, llm


def _conv(pasta) -> int:
    with db.session() as s:
        c = db.Conversation(kind="agent", workspace=str(pasta))
        s.add(c)
        s.commit()
        return c.id


def _roda(monkeypatch, pasta, roteiro):
    async def none(*a):
        return None

    passo = {"n": 0}

    async def fake_stream(provider, model, messages, tools, num_ctx, effort=None, **kw):
        i = passo["n"]
        passo["n"] += 1
        if i < len(roteiro):
            yield "done", {"tool_calls": [{"id": f"c{i}", **roteiro[i]}]}
        else:
            yield "content", "Pronto."
            yield "done", {"tool_calls": []}

    monkeypatch.setattr(llm, "chat_stream", fake_stream)
    monkeypatch.setattr(llm, "context_limit", none)
    monkeypatch.setattr(llm, "capabilities", none)

    async def cena():
        conv = _conv(pasta)
        run = agent.Run(conv)
        req = agent.RunRequest(content="faça", provider="lmstudio", model="m", mode="agent", permission="bypass")
        return [ev async for ev in agent.run_agent(conv, req, run)]

    eventos = asyncio.run(cena())
    return [e["message"]["content"] for e in eventos
            if e["type"] == "event" and e["message"]["meta"].get("kind") == "nudge"
            and "ainda não tem lista de tarefas" in e["message"]["content"]]


def _escreve(nome):
    return {"name": "write_file", "arguments": {"path": nome, "content": "x\n"}}


def test_pedido_com_varios_passos_sem_lista_recebe_um_lembrete(monkeypatch, tmp_path):
    lembretes = _roda(monkeypatch, tmp_path, [_escreve("a.txt"), _escreve("b.txt"), _escreve("c.txt"), _escreve("d.txt")])
    assert len(lembretes) == 1  # uma vez por execução, não a cada passo


def test_pedido_de_um_passo_nao_recebe(monkeypatch, tmp_path):
    assert _roda(monkeypatch, tmp_path, [_escreve("a.txt")]) == []


def test_pedido_so_de_leitura_nao_recebe(monkeypatch, tmp_path):
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    ler = {"name": "list_dir", "arguments": {"path": "."}}
    assert _roda(monkeypatch, tmp_path, [ler, ler, ler, ler]) == []


def _lembretes_parada(monkeypatch, pasta, roteiro):
    """Os lembretes de lista parada (o outro filtro, _roda, pega só o de lista que não existe)."""
    async def none(*a):
        return None

    passo = {"n": 0}

    async def fake_stream(provider, model, messages, tools, num_ctx, effort=None, **kw):
        i = passo["n"]
        passo["n"] += 1
        if i < len(roteiro):
            yield "done", {"tool_calls": [{"id": f"c{i}", **roteiro[i]}]}
        else:
            yield "content", "Pronto."
            yield "done", {"tool_calls": []}

    monkeypatch.setattr(llm, "chat_stream", fake_stream)
    monkeypatch.setattr(llm, "context_limit", none)
    monkeypatch.setattr(llm, "capabilities", none)

    async def cena():
        conv = _conv(pasta)
        run = agent.Run(conv)
        req = agent.RunRequest(content="faça", provider="lmstudio", model="m", mode="agent", permission="bypass")
        return [ev async for ev in agent.run_agent(conv, req, run)]

    return [e["message"]["content"] for e in asyncio.run(cena())
            if e["type"] == "event" and e["message"]["meta"].get("kind") == "nudge"
            and "não é atualizada" in e["message"]["content"]]


def _lista(*status):
    return {"name": "update_tasks", "arguments": {"tasks": [{"text": f"passo {i}", "status": s}
                                                          for i, s in enumerate(status, 1)]}}


def test_lista_esquecida_recebe_lembrete_com_o_item_em_andamento(monkeypatch, tmp_path):
    escritas = [_escreve(f"{n}.txt") for n in "abcdefg"]
    lembretes = _lembretes_parada(monkeypatch, tmp_path, [_lista("doing", "pending", "pending"), *escritas])
    assert len(lembretes) == 1 and "'passo 1' em andamento" in lembretes[0] and "3 itens abertos" in lembretes[0]


def test_lista_atualizada_no_caminho_nao_recebe(monkeypatch, tmp_path):
    roteiro = [_lista("doing", "pending"), _escreve("a.txt"), _escreve("b.txt"), _escreve("c.txt"),
               _lista("done", "doing"), _escreve("d.txt"), _escreve("e.txt"), _escreve("f.txt"), _lista("done", "done")]
    assert _lembretes_parada(monkeypatch, tmp_path, roteiro) == []


def test_pedido_que_ja_criou_a_lista_nao_recebe(monkeypatch, tmp_path):
    lista = {"name": "update_tasks", "arguments": {"tasks": [{"text": "a", "status": "doing"}, {"text": "b"}, {"text": "c"}]}}
    assert _roda(monkeypatch, tmp_path, [lista, _escreve("a.txt"), _escreve("b.txt"), _escreve("c.txt")]) == []
