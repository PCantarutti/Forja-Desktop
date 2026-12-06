from app import subagents


def test_e_bug_reconhece_pedido_de_correcao():
    assert subagents.E_BUG.search("Corrija o cálculo de juros que dá errado com negativos")
    assert subagents.E_BUG.search("fix crash on empty input")
    assert not subagents.E_BUG.search("Crie a tela de login com validação")


def test_reproducao_diz_se_o_teste_reproduz():
    assert "JÁ PASSA" in subagents.reproducao("pytest -q", "ok", "1 passed")
    t = subagents.reproducao("pytest -q", "error", "AssertionError: 3 != 4")
    assert "FALHA agora" in t and "AssertionError" in t and "não altere o teste" in t
