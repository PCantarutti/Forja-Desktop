"""Fase 1 do porte do DeepSeek Harness: glob/grep, ler antes de escrever, spill de saída grande."""
import os
import time

import pytest

from app import busca, config, tools  # noqa: F401  (busca registra glob/grep)
from app.tools import LIDOS, ToolError, esquecer_lidos, lidos_da_conversa, run_tool, spill


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("def soma(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "src" / "b.ts").write_text("export const SOMA = 1\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.py").write_text("def soma(): pass\n", encoding="utf-8")
    return tmp_path


def test_glob_sem_barra_casa_nome_em_qualquer_profundidade(ws):
    out = run_tool("glob", {"pattern": "*.py"}, ws)
    assert out.splitlines() == ["src/a.py"]  # node_modules fica de fora


def test_glob_com_barra_casa_caminho(ws):
    assert run_tool("glob", {"pattern": "src/*.ts"}, ws) == "src/b.ts"
    assert "nenhum" in run_tool("glob", {"pattern": "lib/*.ts"}, ws)


def test_grep_devolve_arquivo_linha_trecho(ws):
    out = run_tool("grep", {"pattern": r"def soma"}, ws)
    assert out == "src/a.py:1: def soma(a, b):"
    assert "b.ts" in run_tool("grep", {"pattern": "soma"}, ws)             # sem diferenciar maiúsculas
    assert "b.ts" not in run_tool("grep", {"pattern": "soma", "include": "*.py"}, ws)
    assert "nenhuma" in run_tool("grep", {"pattern": "soma", "case_sensitive": True, "include": "*.ts"}, ws)


def test_grep_regex_invalida_vira_erro_legivel(ws):
    with pytest.raises(ToolError, match="Regex inválida"):
        run_tool("grep", {"pattern": "("}, ws)


def test_editar_sem_ler_recusa_e_depois_de_ler_passa(ws):
    tok = LIDOS.set({})
    try:
        with pytest.raises(ToolError, match="ainda não foi lido"):
            run_tool("edit_file", {"path": "src/a.py", "old_str": "a + b", "new_str": "b + a"}, ws)
        # write_file: quem chama acha que está criando; a mensagem diz que o arquivo já existe
        with pytest.raises(ToolError, match="já existe nesta pasta e você não o leu"):
            run_tool("write_file", {"path": "src/a.py", "content": "x"}, ws)
        run_tool("write_file", {"path": "novo.py", "content": "x\n"}, ws)       # arquivo novo: livre
        run_tool("edit_file", {"path": "novo.py", "old_str": "x", "new_str": "y"}, ws)  # quem escreveu leu
        run_tool("read_file", {"path": "src/a.py"}, ws)
        run_tool("edit_file", {"path": "src/a.py", "old_str": "a + b", "new_str": "b + a"}, ws)
        run_tool("edit_file", {"path": "src/a.py", "old_str": "b + a", "new_str": "a + b"}, ws)  # segue valendo
    finally:
        LIDOS.reset(tok)


def test_arquivo_que_mudou_depois_da_leitura_pede_releitura(ws):
    tok = LIDOS.set({})
    try:
        run_tool("read_file", {"path": "src/a.py"}, ws)
        alvo = ws / "src" / "a.py"
        alvo.write_text("def soma(a, b):\n    return b + a  # mexido\n", encoding="utf-8")
        os.utime(alvo, ns=(time.time_ns(), time.time_ns() + 10**9))
        with pytest.raises(ToolError, match="mudou depois"):
            run_tool("edit_file", {"path": "src/a.py", "old_str": "b + a", "new_str": "a + b"}, ws)
    finally:
        LIDOS.reset(tok)


def test_edit_de_varias_linhas_em_arquivo_crlf(ws):
    """Git no Windows (autocrlf): o read_file mostra sem \r e o modelo manda \n; o arquivo continua CRLF."""
    alvo = ws / "crlf.js"
    alvo.write_bytes(b"function a() {\r\n  return 1;\r\n}\r\n")
    run_tool("edit_file", {"path": "crlf.js", "old_str": "function a() {\n  return 1;",
                           "new_str": "function a() {\n  return 2;"}, ws)
    assert alvo.read_bytes() == b"function a() {\r\n  return 2;\r\n}\r\n"


def test_leitura_vale_no_turno_seguinte_ate_o_contexto_perder(ws):
    """Conversa 300: a IA escreveu o weapon.js no turno 6 e o edit do turno 8 foi recusado sem motivo."""
    def turno():
        return LIDOS.set(lidos_da_conversa("t-lidos"))
    tok = turno()
    try:
        run_tool("write_file", {"path": "arma.js", "content": "balanco = 1.9\n"}, ws)
    finally:
        LIDOS.reset(tok)
    tok = turno()  # outra mensagem do usuário, mesma conversa: o arquivo não mudou
    try:
        run_tool("edit_file", {"path": "arma.js", "old_str": "1.9", "new_str": "0.9"}, ws)
    finally:
        LIDOS.reset(tok)
    esquecer_lidos("t-lidos")  # histórico resumido ou retrocedido
    tok = turno()
    try:
        with pytest.raises(ToolError, match="ainda não foi lido"):
            run_tool("edit_file", {"path": "arma.js", "old_str": "0.9", "new_str": "0.5"}, ws)
    finally:
        LIDOS.reset(tok)
    tok = LIDOS.set(lidos_da_conversa("t-outra"))  # outra conversa não herda a leitura
    try:
        with pytest.raises(ToolError, match="ainda não foi lido"):
            run_tool("edit_file", {"path": "arma.js", "old_str": "0.9", "new_str": "0.5"}, ws)
    finally:
        LIDOS.reset(tok)


def test_spill_guarda_o_inteiro_e_o_read_file_le_de_la(ws):
    grande = "\n".join(f"linha {i}" for i in range(10_000))
    curto = spill(grande, "t/c1")
    assert len(curto) < len(grande) and "Resultado completo em:" in curto
    caminho = curto.rsplit("Resultado completo em: ", 1)[1].split(". Leia", 1)[0]
    assert tools.SPILL_DIR in tools.Path(caminho).parents
    out = run_tool("read_file", {"path": caminho, "start_line": 5000, "end_line": 5000}, ws)
    assert "linha 4999" in out
    assert "linha 9999" in run_tool("grep", {"pattern": "linha 9999$", "path": caminho}, ws)
    assert spill("pouco", "t/c2") == "pouco"


def test_spill_cresce_com_a_janela(ws):
    # conversa 313: transcrição de 55k cortada em 24k com janela de 131k
    texto = "x" * 55_000
    tok = config.JANELA.set(131_072)
    try:
        assert spill(texto, "t/c3") == texto
    finally:
        config.JANELA.reset(tok)
    tok = config.JANELA.set(8_192)
    try:
        assert "Resultado completo em:" in spill(texto, "t/c4")
    finally:
        config.JANELA.reset(tok)


def test_read_file_avisa_fim_e_continuacao(ws):
    (ws / "l.txt").write_text("\n".join(str(i) for i in range(1, 11)), encoding="utf-8")
    assert "Use start_line=4 para continuar" in run_tool("read_file", {"path": "l.txt", "end_line": 3}, ws)
    assert "(Fim do arquivo - 10 linhas)" in run_tool("read_file", {"path": "l.txt", "start_line": 8}, ws)
    with pytest.raises(ToolError, match="passa do fim"):
        run_tool("read_file", {"path": "l.txt", "start_line": 50}, ws)
