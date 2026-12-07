"""Carimbo `perfis` do /api/activity: muda quando um perfil de modelo local é salvo ou excluído, para o painel IA
local do PC e o do celular relerem a lista sem trocar de tela."""
from app import localai


def test_carimbo_muda_ao_salvar_e_excluir(monkeypatch):
    cfg: dict = {}
    monkeypatch.setattr(localai, "read_config", lambda: dict(cfg))
    monkeypatch.setattr(localai, "write_config", lambda d: (cfg.clear(), cfg.update(d)))
    monkeypatch.setattr(localai, "defaults_for", lambda path: {"ctx": 4096, "ngl": 99})
    vazio = localai.carimbo_perfis()
    assert vazio == localai.carimbo_perfis()            # estável sem mudança
    localai.save_preset("m.gguf", "rapido", {"ctx": 8192})
    salvo = localai.carimbo_perfis()
    assert salvo != vazio
    localai.delete_preset("m.gguf", "rapido")
    assert localai.carimbo_perfis() not in (salvo,)
