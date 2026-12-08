"""Fase 3 do porte do DeepSeek Harness: system prompt fixo, contexto de execução à parte."""
import asyncio

from app import agent, compact, db, llm


def test_base_nao_depende_do_modo_nem_do_plano():
    base = agent.prompt_base("native")
    assert "MODO PLANO" not in base and "Plano aprovado" not in base
    assert base == agent.prompt_base("native")
    plano = agent.contexto_runtime("plan", None, False, ["delegate_task"])
    assert "MODO PLANO ATIVO" in plano and "Concordar na conversa não aprova" in plano
    aprovado = agent.contexto_runtime("edits", "# X\n1. y", False, [])
    assert "Aceitar edições" in aprovado and "1. y" in aprovado


def test_fora_do_plano_proibe_planejar():
    # conversa 308: Qwen4 no Manual chamou exit_plan_mode por conta própria (a ferramenta fica sempre no catálogo)
    manual = agent.contexto_runtime("manual", None, False, ["read_file", "exit_plan_mode"])
    assert "Modo Plano DESLIGADO" in manual
    assert "DESLIGADO" not in agent.contexto_runtime("plan", None, False, ["exit_plan_mode"])
    assert "SÓ no modo Plano" in agent.EXIT_PLAN.description


def test_contexto_so_e_regravado_quando_muda(monkeypatch):
    prefixos = []

    async def stream(provider, model, messages, tools, num_ctx, effort=None, **kw):
        prefixos.append(messages[0]["content"])
        yield "content", "ok"
        yield "done", {"tool_calls": []}

    async def none(*a):
        return None

    monkeypatch.setattr(llm, "chat_stream", stream)
    monkeypatch.setattr(llm, "context_limit", none)
    monkeypatch.setattr(llm, "capabilities", none)

    async def scenario():
        with db.session() as s:
            c = db.Conversation(kind="agent")
            s.add(c)
            s.commit()
            conv = c.id
        for texto, modo in (("a", "manual"), ("b", "manual"), ("c", "auto")):
            run = agent.Run(conv)
            req = agent.RunRequest(content=texto, provider="lmstudio", model="m", mode="agent", permission=modo)
            async for _ in agent.run_agent(conv, req, run):
                pass
        return conv

    conv = asyncio.run(scenario())
    with db.session() as s:
        ctxs = [m.content for m in s.get(db.Conversation, conv).messages if (m.meta or {}).get("kind") == "contexto"]
    assert len(ctxs) == 2 and "Automático" in ctxs[-1]  # manual (1x, repetido não regrava), depois auto
    assert len(set(prefixos)) == 1


def test_resumo_que_engole_o_contexto_o_repoe():
    msgs = [db.Message(id=1, role="user", content="oi"),
            db.Message(id=2, role="event", content="Contexto atual de execução. X",
                       meta={"kind": "contexto", "to_model": True}),
            db.Message(id=3, role="assistant", content="ok"),
            db.Message(id=4, role="event", content="resumo", meta={"kind": "summary", "covers_until": 3}),
            db.Message(id=5, role="user", content="e agora")]
    hist = agent.build_history(msgs, "native", contexto=True)
    junto = hist[1]["content"]  # mensagens de usuário seguidas são fundidas
    assert junto.index(compact.retomada("resumo")) < junto.index("Contexto atual de execução. X") < junto.index("e agora")


def test_avisa_troca_de_modo_e_de_modelo(monkeypatch):
    async def stream(provider, model, messages, tools, num_ctx, effort=None, **kw):
        yield "content", "ok"
        yield "done", {"tool_calls": []}

    async def none(*a):
        return None

    monkeypatch.setattr(llm, "chat_stream", stream)
    monkeypatch.setattr(llm, "context_limit", none)
    monkeypatch.setattr(llm, "capabilities", none)

    async def scenario():
        with db.session() as s:
            c = db.Conversation(kind="agent")
            s.add(c)
            s.commit()
            conv = c.id
        for modelo, modo in (("m1", "manual"), ("m1", "manual"), ("m2", "auto")):
            run = agent.Run(conv)
            req = agent.RunRequest(content="x", provider="lmstudio", model=modelo, mode="agent", permission=modo)
            async for _ in agent.run_agent(conv, req, run):
                pass
        return conv

    conv = asyncio.run(scenario())
    with db.session() as s:
        avisos = [m.content for m in s.get(db.Conversation, conv).messages if (m.meta or {}).get("kind") == "mudanca"]
    assert any("[modelo trocado: as respostas acima foram geradas por m1" in a and "com m2]" in a for a in avisos)
    assert any("mudou de Manual para Automático" in a for a in avisos)
    assert len(avisos) == 2  # o 2º turno, igual ao 1º, não avisa nada


def test_local_mantem_o_contexto_antigo_no_lugar():
    """Contexto que muda no meio do turno (run_task gravou o convencoes.md): na nuvem só a versão nova vai; no
    local a antiga fica onde estava, para o prompt seguinte ser o anterior + o que veio depois (cache inteiro)."""
    ctx = lambda i, t: db.Message(id=i, role="event", content=t, meta={"kind": "contexto", "to_model": True})
    msgs = [db.Message(id=1, role="user", content="oi"), ctx(2, "Contexto A"),
            db.Message(id=3, role="assistant", content="ok"), ctx(4, "Contexto B")]
    nuvem = [m["content"] for m in agent.build_history(msgs, "native", contexto=True)]
    local = [m["content"] for m in agent.build_history(msgs, "native", contexto=True, prefixo_estavel=True)]
    assert not any("Contexto A" in c for c in nuvem) and any("Contexto B" in c for c in nuvem)
    antes = [m["content"] for m in agent.build_history(msgs[:3], "native", contexto=True, prefixo_estavel=True)]
    assert local[:len(antes)] == antes and "Contexto B" in local[-1]


def test_convencoes_so_com_titulo_nao_entra_no_prompt(tmp_path):
    from app import convencoes
    (tmp_path / convencoes.ARQUIVO).parent.mkdir(parents=True)
    (tmp_path / convencoes.ARQUIVO).write_text("# Convenções do projeto\n\n", encoding="utf-8")
    assert convencoes.texto_para_prompt(tmp_path) == ""


def test_data_fica_no_contexto_e_nao_no_system():
    """Conversa 310: a virada da meia-noite mudava o "Hoje é" no começo do system e o llama.cpp relia 180 mil
    tokens. No contexto, o dia novo entra como um contexto a mais no fim do histórico."""
    from datetime import date
    hoje = f"Hoje é {date.today():%d/%m/%Y}"
    assert hoje not in agent.prompt_base("native")
    assert hoje in agent.contexto_runtime("manual", None, False, [])
    assert hoje in agent.system_prompt("native")  # subagente recebe system + contexto juntos


def _passo(i, thinking="pensei bastante", resultado="x" * 3000):
    chamada = db.Message(id=i, role="assistant", content="", thinking=thinking,
                         tool_calls=[{"id": f"c{i}", "name": "read_file", "arguments": {"path": "a.py"}}])
    return [chamada, db.Message(id=i + 1, role="tool", content=resultado, tool_call_id=f"c{i}",
                                name="read_file", status="ok")]


def test_poda_funda_encurta_resultados_e_tira_raciocinio_antigo():
    """A poda já relê o histórico do 1º trecho podado em diante; então ela libera o máximo de uma vez: resultado
    antigo acima de 2k vira cabeça e cauda, e o raciocínio das respostas antigas sai. Os últimos ficam inteiros."""
    msgs = [db.Message(id=1, role="user", content="faça")]
    for i in range(10, 10 + 2 * 14, 2):  # 14 leituras: o corte (blocos de 8, mantém 4) poda as 8 primeiras
        msgs += _passo(i)
    hist = agent.build_history(msgs, "native", reasoning_back=True, prefixo_estavel=True, podar=True)
    resultados = [m["content"] for m in hist if m["role"] == "tool"]
    raciocinios = [m.get("reasoning_content") for m in hist if m["role"] == "assistant"]
    assert all("[... meio do resultado podado ...]" in r for r in resultados[:8])
    assert all(r == "x" * 3000 for r in resultados[8:])
    assert raciocinios[:8] == [None] * 8 and all(r == "pensei bastante" for r in raciocinios[8:])
    # sem poda, nada muda (o prefixo estável continua levando o raciocínio de tudo)
    cheio = agent.build_history(msgs, "native", reasoning_back=True, prefixo_estavel=True)
    assert all(m.get("reasoning_content") for m in cheio if m["role"] == "assistant")


def test_poda_sem_corte_nao_tira_raciocinio():
    msgs = [db.Message(id=1, role="user", content="faça")]
    for i in range(10, 16, 2):  # 3 leituras: abaixo de PODA_MANTEM + PODA_BLOCO, o corte é 0
        msgs += _passo(i)
    hist = agent.build_history(msgs, "native", reasoning_back=True, prefixo_estavel=True, podar=True)
    assert all(m.get("reasoning_content") for m in hist if m["role"] == "assistant")


def test_sem_visao_nenhuma_imagem_vai_ao_modelo(tmp_path):
    """Cópia da conversa 310: Qwen4 sem mmproj e prints antigos no histórico; o llama-server recusava o pedido
    inteiro ("image input is not supported") e a conversa parava de responder."""
    png = tmp_path / "print.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    img = {"kind": "image", "path": str(png), "name": "print.png", "mime": "image/png"}
    msgs = [db.Message(id=1, role="user", content="olhe", meta={"attachments": [img]}),
            db.Message(id=2, role="assistant", content="", tool_calls=[{"id": "c2", "name": "browser_screenshot",
                                                                        "arguments": {}}]),
            db.Message(id=3, role="tool", content="print tirado", tool_call_id="c2", name="browser_screenshot",
                       status="ok", meta={"attachments": [img]})]

    def tem_imagem(hist):
        return any(isinstance(m["content"], list) and any(p.get("type") == "image_url" for p in m["content"])
                   for m in hist)

    assert tem_imagem(agent.build_history(msgs, "native", caps={"tools", "vision"}, prefixo_estavel=True))
    sem = agent.build_history(msgs, "native", caps={"tools"}, prefixo_estavel=True)
    assert not tem_imagem(sem)
    assert "não tem visão" in sem[1]["content"]  # o anexo do usuário vira nota


def _leitura(i, caminho, conteudo="y" * 3000, nome="read_file"):
    chamada = db.Message(id=i, role="assistant", content="",
                         tool_calls=[{"id": f"c{i}", "name": nome, "arguments": {"path": caminho}}])
    return [chamada, db.Message(id=i + 1, role="tool", content=conteudo, tool_call_id=f"c{i}", name=nome,
                                status="ok")]


def test_leitura_podada_deixa_de_contar_como_lida():
    """A poda encurta a leitura antiga; a guarda não pode deixar o modelo reescrever de memória o que já não vê."""
    msgs = [db.Message(id=1, role="user", content="faça")]
    msgs += _leitura(10, "velho.py")                         # lido no começo e nunca mais: sai
    msgs += _leitura(12, "relido.py")                        # lido no começo...
    msgs += _leitura(14, "pequeno.py", conteudo="curto")     # abaixo de 2k: a poda não encurta, fica
    msgs += _leitura(16, "escrito.py")                       # lido e depois escrito: viu o que escreveu, fica
    for i in range(18, 18 + 2 * 9, 2):
        msgs += _leitura(i, f"outro{i}.py")
    msgs += _leitura(40, "escrito.py", conteudo="Arquivo editado", nome="edit_file")
    msgs += _leitura(42, "relido.py")                        # ...e relido no fim: fica
    msgs += _leitura(44, "ultimo.py")
    _, podado_ate = agent.zona_podada(msgs)
    assert podado_ate  # há zona podada
    fora = agent.leituras_podadas(msgs)
    assert "velho.py" in fora
    assert not {"relido.py", "pequeno.py", "escrito.py", "ultimo.py"} & fora


def test_esquecer_arquivos_tira_da_lista_de_lidos(tmp_path):
    from app import tools
    (tmp_path / "a.py").write_text("x", encoding="utf-8")
    tok = tools.LIDOS.set({})
    try:
        tools.marcar_lido(tmp_path / "a.py")
        assert tools.LIDOS.get()
        tools.esquecer_arquivos(tmp_path, ["a.py", "../fora.py"])  # caminho inválido é ignorado
        assert tools.LIDOS.get() == {}
    finally:
        tools.LIDOS.reset(tok)


def test_poda_desligavel_nas_configuracoes():
    from app import config, settings
    settings.update({"poda": False})
    try:
        assert config.PODA is False and settings.public()["poda"] is False
    finally:
        settings.update({"poda": True})
    assert config.PODA is True
