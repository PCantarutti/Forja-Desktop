"""Compactação de contexto.

Quando o prompt estimado passa de COMPACT_AT da janela, as mensagens anteriores aos últimos
KEEP_TURNS turnos viram um resumo (gerado pelo próprio modelo). O resumo é salvo como evento
`summary` com `covers_until` = id da última mensagem resumida; o histórico enviado ao modelo
passa a ser: system → resumo → mensagens depois de covers_until. Nada é apagado do banco.
O corte é sempre antes de uma mensagem do usuário, então pares tool_call/resultado nunca se separam.
"""
from __future__ import annotations

import json

from . import llm
from .parsing import split_think

KEEP_TURNS = 2
MAX_RESULT_CHARS = 1500
MAX_USER_DEPOIS = 2000  # pedido mantido depois do corte, mostrado ao resumidor só para alinhar o checkpoint
# Poda sem modelo, antes de gastar uma chamada de resumo (DeepSeek Harness, compaction-tool-result-pruner):
# resultado de ferramenta antigo e grande fica com cabeça e cauda.
PODA_MANTEM = 4   # os últimos resultados ficam inteiros: é neles que o modelo está trabalhando
PODA_BLOCO = 8    # E4: o corte anda de 8 em 8 resultados, não a cada passo (cada poda invalida o cache)


# Poda funda: cada poda já custa reler o histórico do 1º trecho podado em diante (no Qwen4 híbrido, quase tudo:
# 161 mil tokens, 14 min, na conversa 310). Então que ela libere bastante de uma vez: resultado antigo acima de 2k
# vira cabeça e cauda curtas (antes só acima de 8k), e o raciocínio das respostas antigas sai (agent.build_history).
PODA_FUNDA_ACIMA = 2048
PODA_FUNDA_CABECA = 1024
PODA_FUNDA_CAUDA = 512


def podar(texto: str) -> str:
    if len(texto) <= PODA_FUNDA_ACIMA:
        return texto
    return texto[:PODA_FUNDA_CABECA] + "\n\n[... meio do resultado podado ...]\n\n" + texto[-PODA_FUNDA_CAUDA:]


def retomada(resumo: str) -> str:
    """Como o resumo entra no histórico mandado ao modelo."""
    return ("Este é um checkpoint gerado automaticamente, que condensa uma parte anterior da conversa para "
            "liberar contexto. O que ele registra já aconteceu: siga a partir dele sem repeti-lo. As mensagens "
            "depois dele são a conversa real e valem mais: se uma delas responde, muda ou cancela algo do "
            "checkpoint (uma pergunta \"posso seguir?\" já respondida, uma pendência já feita), vale a mensagem. "
            "Continue a tarefa direto do pedido mais recente, sem comentar este checkpoint.\n\n"
            f"<resumo-compactado>\n{resumo}\n</resumo-compactado>")


def last_summary(msgs) -> tuple[str, int] | None:
    for m in reversed(msgs):
        if m.role == "event" and (m.meta or {}).get("kind") == "summary":
            return m.content, m.meta["covers_until"]
    return None


def split_point(msgs) -> int | None:
    """Id da última mensagem a resumir, ou None se não há o que compactar."""
    prev = last_summary(msgs)
    covered = prev[1] if prev else 0
    users = [i for i, m in enumerate(msgs) if m.role == "user"]
    if len(users) <= KEEP_TURNS:
        return None
    cut = users[-KEEP_TURNS]  # primeira mensagem mantida
    candidates = [m for m in msgs[:cut] if m.id > covered and m.role != "event"]
    return candidates[-1].id if candidates else None


def transcript(msgs, until: int, max_chars: int) -> str:
    """O que vai ao modelo que resume: o resumo anterior, o trecho a condensar e — só para alinhar o checkpoint —
    os pedidos do usuário que ficam inteiros depois do corte. Sem eles o resumo de 07/12/2026 (conversa 308) fechou
    com "aguardando confirmação para a Etapa 4" logo antes de um "Siga para a etapa 4" que ele não via."""
    prev = last_summary(msgs)
    covered = prev[1] if prev else 0
    lines = []
    for m in msgs:
        if m.id <= covered or m.id > until or m.role == "event":
            continue
        if m.role == "user":
            lines.append(f"USUÁRIO: {m.content}")
        elif m.role == "assistant":
            if m.content:
                lines.append(f"ASSISTENTE: {m.content}")
            for c in m.tool_calls or []:
                lines.append(f"ASSISTENTE chamou {c['name']}({json.dumps(c['arguments'], ensure_ascii=False)[:500]})")
        elif m.role == "tool":
            lines.append(f"RESULTADO {m.name} [{m.status}]: {m.content[:MAX_RESULT_CHARS]}")
    cabeca = f"[Resumo anterior]\n{prev[0]}\n\n" if prev else ""
    depois = []  # o que fica inteiro depois do corte, comprimido: pedidos inteiros, ações em uma linha, sem resultados
    for m in msgs:
        if m.id <= until or m.role == "event":
            continue
        if m.role == "user":
            depois.append(f"USUÁRIO: {m.content[:MAX_USER_DEPOIS]}")
        elif m.role == "assistant":
            if m.content:
                depois.append(f"ASSISTENTE: {m.content[:300]}")
            depois += [f"ASSISTENTE chamou {c['name']}({json.dumps(c['arguments'], ensure_ascii=False)[:150]})"
                       for c in m.tool_calls or []]
        elif m.role == "tool":
            depois.append(f"RESULTADO {m.name} [{m.status}]")
    cauda = "\n".join(depois)
    if len(cauda) > max_chars // 4:  # turno enorme depois do corte: o fim é o que importa para o Próximo passo
        cauda = "[...]\n" + cauda[-(max_chars // 4):]
    cauda = ("\n\n[CONTINUAÇÃO — estas mensagens seguem inteiras no histórico depois do checkpoint; aqui vão comprimidas "
             "só para você saber o que já foi respondido e feito. Não as resuma]\n" + cauda) if depois else ""
    # Estourou: sai o começo do trecho, nunca o resumo anterior (carrega tudo o que veio antes) nem a cauda; os
    # pedidos do usuário do pedaço cortado continuam, que são o que o checkpoint mais precisa guardar.
    sobra = max(max_chars - len(cabeca) - len(cauda), 2000)
    cortados = []
    while lines and len("\n\n".join(cortados + lines)) > sobra:
        linha = lines.pop(0)
        if linha.startswith("USUÁRIO: "):
            cortados.append(linha[:MAX_USER_DEPOIS])
    if cortados:
        cortados.insert(0, "[Começo do trecho omitido por tamanho; os pedidos do usuário dele seguem abaixo]")
    return cabeca + "\n\n".join(cortados + lines) + cauda


# Modelo estruturado do DeepSeek Harness (compaction-basic/summarizer.ts), traduzido. Seção fixa em vez
# de "resuma": o que some num resumo livre é justamente pendência, erro resolvido e pedido literal.
PROMPT = """Você é o motor de compactação de um agente de programação. Condense a conversa que vem na próxima mensagem num checkpoint estruturado que permita a outro modelo retomar o trabalho sem perder nada essencial.

Escreva EXATAMENTE a estrutura Markdown abaixo, com todas as seções, nesta ordem. Tópicos curtos, não parágrafos. Seção sem conteúdo leva "(nenhum)" — nunca a omita.

## Pedido e intenção
- [objetivos do usuário, originais e como evoluíram; cite literalmente quando a redação importa]

## Mensagens do usuário
- [TODAS as mensagens do usuário, em ordem, literais (as longas, com o essencial literal e o resto condensado); as de um resumo anterior já concluídas podem virar uma linha]

## Conceitos técnicos
- [tecnologias, frameworks, padrões e convenções em jogo]

## Arquivos e código
- [caminho exato: por que importa, mudanças ou trechos-chave]

## Erros e correções
- [erro: como foi resolvido, e o que o usuário disse sobre ele]

## Pendências
- [o que foi pedido explicitamente e ainda não foi feito]

## Trabalho atual
- [exatamente o que estava em andamento neste ponto; se houve update_tasks, a última lista inteira, com o status de cada item]

## Próximo passo
- [a próxima ação, alinhada ao pedido mais recente, com a frase literal do usuário que a pede, ou "(nenhum)"]

## Contexto crítico
- [decisões e motivos, restrições, preferências do usuário, dúvidas abertas, dados necessários para continuar]

Regras:
- Preserve exatamente caminhos, comandos, mensagens de erro, identificadores, números e assinaturas.
- Registre com fidelidade o que o usuário pediu e corrigiu, principalmente as correções.
- Não mencione este pedido de resumo nem que o contexto foi compactado.
- Escreva só o checkpoint: não chame ferramenta nem faça mais nada.
- Se vier uma [CONTINUAÇÃO], ela NÃO entra no checkpoint (o modelo vai lê-la inteira logo depois), mas manda nele: o que ela já responde ou já fez não fica como "aguardando confirmação", dúvida aberta nem Pendência, e o Próximo passo segue o pedido mais recente dela, descontado o que ela mostra já feito.
- Não invente: nada que não esteja na conversa (pedido, resposta do usuário, arquivo, resultado de teste).
- Se a conversa começar com um [Resumo anterior], ele é um checkpoint ANTERIOR. Não o copie inteiro: mantenha o que ainda vale, descarte o que ficou velho e funda o novo num resumo só, com a mesma estrutura.
- Escreva no idioma da conversa."""


async def summarize(provider: str, model: str, text: str, num_ctx: int, slot: int | None = None) -> str:
    out = ""
    messages = [{"role": "system", "content": PROMPT}, {"role": "user", "content": text}]
    async for kind, val in llm.chat_stream(provider, model, messages, None, num_ctx, think=False,
                                           **({"slot": slot} if slot is not None else {})):
        if kind == "content":
            out += val
    return split_think(out)[1].strip()


def split_point_turno(msgs, manter: int = PODA_MANTEM) -> int | None:
    """Dentro de um turno só: id da última mensagem a resumir, deixando as `manter` últimas ferramentas inteiras.
    O corte cai no fim de um bloco de resultados, para o que fica começar numa resposta do assistente (resultado
    de ferramenta sem a chamada dele quebra o formato nativo)."""
    prev = last_summary(msgs)
    covered = prev[1] if prev else 0
    ferramentas = [i for i, m in enumerate(msgs) if m.role == "tool" and m.id > covered]
    if len(ferramentas) <= manter + 2:
        return None
    i = ferramentas[-manter - 1]
    while i + 1 < len(msgs) and msgs[i + 1].role == "tool":
        i += 1
    if i + 1 >= len(msgs):
        return None
    return msgs[i].id
