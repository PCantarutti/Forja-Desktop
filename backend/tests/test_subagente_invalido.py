"""Subagente com modelo inválido (provedor apagado ou renomeado) não derruba o turno: a chamada volta como
erro e o agente segue. Conversa 303: explore com os slots em "ollama-cloudsg2" virava "Erro interno"."""
import asyncio

from app import agent, config, db, llm


def _conv(pasta) -> int:
    with db.session() as s:
        c = db.Conversation(kind="agent", workspace=str(pasta))
        s.add(c)
        s.commit()
        return c.id


def test_explore_com_provedor_inexistente_vira_erro_da_chamada(monkeypatch, tmp_path):
    # A tela de Configurações recusa salvar isto; o estado aparece quando o provedor é apagado/renomeado depois
    monkeypatch.setattr(config, "SUBAGENTS", {"rapido": {"provider": "nao-existe", "model": "x"},
                                              "capaz": {"provider": "nao-existe", "model": "x"}})
    passos = {"n": 0}

    async def fake_stream(provider, model, messages, tools, num_ctx, effort=None, **kw):
        if provider == "nao-existe":
            raise llm.LLMError("Provider desconhecido: nao-existe")
        passos["n"] += 1
        if passos["n"] == 1:
            yield "done", {"tool_calls": [{"id": "e1", "name": "explore",
                                           "arguments": {"question": "como o jogo trata o multiplayer?"}}]}
        else:
            yield "content", "Li eu mesmo e segui."
            yield "done", {"tool_calls": []}

    async def none(*a, **k):
        return None

    async def capacidades(provider, model, *a, **k):
        if provider == "nao-existe":  # como o real: llm.spec recusa o provedor (foi daqui que a conversa 303 caiu)
            raise llm.LLMError("Provider desconhecido: nao-existe")
        return None

    monkeypatch.setattr(llm, "chat_stream", fake_stream)
    monkeypatch.setattr(llm, "context_limit", none)
    monkeypatch.setattr(llm, "capabilities", capacidades)

    async def cena():
        conv = _conv(tmp_path)
        run = agent.Run(conv)
        req = agent.RunRequest(content="explore", provider="lmstudio", model="m", mode="agent", permission="bypass")
        return [ev async for ev in agent.run_agent(conv, req, run)]

    eventos = asyncio.run(cena())
    resultado = next(e["message"] for e in eventos if e["type"] == "tool_result")
    assert resultado["status"] == "erro" and "O subagente não rodou" in resultado["content"]
    assert passos["n"] == 2  # o turno seguiu depois do erro da chamada
    assert not any(e["type"] == "event" and e["message"]["meta"].get("kind") == "error" for e in eventos)
