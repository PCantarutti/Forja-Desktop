"""Resumo do fim do turno (como no Claude Desktop): só os arquivos da última resposta, com +/- por arquivo."""
from app import checkpoints, db
from app.main import conversation_changes


def _conversa() -> int:
    with db.session() as s:
        c = db.Conversation(kind="agent")
        s.add(c)
        s.commit()
        return c.id


def test_alteracoes_filtradas_pelo_turno(tmp_path):
    conv = _conversa()
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    a.write_text("um\ndois\n", encoding="utf-8")
    checkpoints.record(conv, 10, a)          # turno 10 mexe em a.py
    a.write_text("um\nDOIS\ntres\n", encoding="utf-8")
    checkpoints.record(conv, 20, b)          # turno 20 cria b.py
    b.write_text("novo\n", encoding="utf-8")

    tudo = {f["path"].replace("\\", "/").rsplit("/", 1)[-1] for f in conversation_changes(conv)["files"]}
    assert tudo == {"a.py", "b.py"}

    ultimo = conversation_changes(conv, turn_id=20)["files"]
    assert [(f["status"], f["additions"], f["deletions"]) for f in ultimo] == [("created", 1, 0)]
    anterior = conversation_changes(conv, turn_id=10)["files"]
    assert [(f["additions"], f["deletions"]) for f in anterior] == [(2, 1)]


def test_linha_trocada_sem_quebra_no_fim_conta_mais_um_menos_um(tmp_path):
    """Validação com o Qwen4: acrescentar '!' em "um" (sem \\n no fim) aparecia como +0 −1."""
    conv = _conversa()
    a = tmp_path / "a.txt"
    a.write_text("um", encoding="utf-8")
    checkpoints.record(conv, 5, a)
    a.write_text("um!", encoding="utf-8")
    f = conversation_changes(conv, turn_id=5)["files"][0]
    assert (f["additions"], f["deletions"]) == (1, 1)
