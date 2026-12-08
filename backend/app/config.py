"""Configuração.

Os valores vêm do ambiente (o Electron injeta FORJA_DATA/FORJA_WEB/FORJA_PORT ao subir o backend) e
podem ser sobrescritos em tempo de execução pela tela de Configurações (settings.py aplica os
valores salvos no banco nestes atributos). Por isso todo módulo deve ler `config.X` na hora de usar,
nunca copiar o valor no import.
"""
import os
from pathlib import Path


def data_dir() -> Path:
    """Onde ficam banco, mcp.json e logs. O Electron passa app.getPath('userData')."""
    env = os.getenv("FORJA_DATA")
    if env:
        return Path(env)
    base = os.getenv("APPDATA") or os.path.expanduser("~/.config")
    return Path(base) / "Forja"


DATA_DIR = data_dir()
DATA_DIR.mkdir(parents=True, exist_ok=True)

# Pasta padrão (conversas sem pasta escolhida). Cada conversa escolhe a sua na interface.
WORKSPACE_ROOT = Path(os.getenv("WORKSPACE_ROOT") or Path.home() / "Forja")
# Pasta que Agente/Maestro usam numa conversa nova (Configurações › Pastas). None = o usuário escolhe
# antes do 1º envio. WORKSPACE_ROOT segue como raiz interna (chat, skills, MCP, conversas antigas sem pasta).
WORKSPACE_PADRAO: str | None = None
WORKSPACE_ROOT.mkdir(parents=True, exist_ok=True)
DB_PATH = os.getenv("DB_PATH") or str(DATA_DIR / "forja.db")
MCP_CONFIG = Path(os.getenv("MCP_CONFIG") or DATA_DIR / "mcp.json")
_web = os.getenv("FORJA_WEB", "").strip()
WEB_DIR = Path(_web) if _web else None  # build da interface; None = só API (modo dev com Vite)

NUM_CTX = int(os.getenv("NUM_CTX", "32768"))
MAX_ITERATIONS = int(os.getenv("MAX_ITERATIONS", "25"))
MAX_FILE_BYTES = int(os.getenv("MAX_FILE_BYTES", "1000000"))
# Documento de escritório entra pelo caminho do `documentos.py`, que extrai texto em vez de
# mandar o arquivo inteiro ao modelo: o teto pode ser bem mais folgado que o do texto puro.
MAX_DOC_BYTES = int(os.getenv("MAX_DOC_BYTES", "25000000"))
SHELL_TIMEOUT_MAX = int(os.getenv("SHELL_TIMEOUT_MAX", "300"))
TOOL_TIMEOUT = int(os.getenv("TOOL_TIMEOUT", "300"))  # teto de uma chamada de ferramenta (tools.Tool.timeout)
SEARXNG_URL = os.getenv("SEARXNG_URL", "")  # vazio = web_search usa o DuckDuckGo
COMPACT_AT = float(os.getenv("COMPACT_AT", "0.8"))  # fração da janela que dispara a compactação
# Teto de raciocínio por esforço, em tokens de pensamento. Quem corta é o servidor: ao estourar ele
# fecha o <think> e o modelo responde na MESMA geração — uma requisição só, sem o raciocínio voltar
# como entrada e sem o Forja adivinhar quando interromper.
#
# Isto não é afinação: sem teto, o llama.cpp roda o sampler de reasoning com INT_MAX em modelo com
# tag de thinking, e a fase de pensamento fica ilimitada — trava não determinística e KV cache
# enchendo até cair para a RAM. `localai.argv()` passa o maior valor daqui como --reasoning-budget no
# launch, e cada requisição manda o do seu esforço.
REASONING_BUDGET = {
    "baixo": 0,        # nem pensa: é o esforço de ir direto ao ponto
    "medio": 1024,
    "alto": 2048,
    "maximo": 4096,
    "extremo": 1536,   # o maestro delega em vez de projetar: teto curto de propósito
}
# Afrouxa (>1) ou aperta (<1) todos os tetos acima, sem mexer em código.
REASONING_BUDGET_MULT = float(os.getenv("REASONING_BUDGET_MULT", "1.0"))

# Navegador integrado
BROWSER_IDLE_MINUTES = int(os.getenv("BROWSER_IDLE_MINUTES", "30"))  # 0 = nunca fechar sessão ociosa
BROWSER_SCALE = int(os.getenv("BROWSER_SCALE", "2"))                  # render 1x..3x (vale ao (re)lançar o Chromium)
# Forja Desktop: endpoint CDP do Electron (http://127.0.0.1:PORTA). As abas viram WebContentsViews nativas na
# janela e o espelho (screencast) fica desligado. Vazio = Chromium headless + espelho (modo web/Docker).
BROWSER_CDP = os.getenv("FORJA_CDP", "").strip()
# Token da API local, gerado pelo Electron a cada execução e exigido nas rotas /api (ver main.py).
# Vazio = sem exigência: é o caso do dev com Vite e o do repo Docker, onde o nginx é a fronteira.
API_TOKEN = os.getenv("FORJA_TOKEN", "").strip()

# Chromium do Playwright: no app empacotado quem aponta é o Electron, mas o backend também roda
# sozinho (é o que o README manda fazer para mexer na interface com hot reload) e aí ninguém aponta.
# Sem isto, gerar PDF e abrir o navegador integrado morrem com "Please run playwright install".
for _candidato in (Path(__file__).resolve().parents[2] / "resources" / "ms-playwright",
                   Path(__file__).resolve().parents[2] / "ms-playwright"):
    if _candidato.is_dir():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_candidato))
        break

BROWSER_STREAM = os.getenv("BROWSER_STREAM", "jpeg")                  # jpeg (leve, padrão) | png (sem perda, 3-5x mais pesado)

# Sandbox dos processos do agente (sandbox.py): Job Object no Windows, setrlimit no resto. 0 desliga.
SANDBOX_MEMORIA_MB = -1   # -1 = automático: metade da RAM, no máximo 4 GB
SANDBOX_PROCESSOS = 128   # processos vivos ao mesmo tempo na árvore de um comando (fork bomb)
SANDBOX_CPU = 80          # teto de CPU em %, para o PC continuar usável num build pesado
# Comandos do agente num container Docker (passo 3): desligado | autonomo (Automático, Ignorar permissões,
# Maestro) | sempre. Desligado por padrão: o Docker Desktop consome RAM que um PC com IA local pode não ter.
SANDBOX_ISOLADO = "desligado"
EDICAO = "texto"  # formato do edit_file: texto (old_str) | ancora (hashline: LINHA:HASH do read_file)
REVISAO = "avisa"  # E8: revisão de código por critério de aceite (off | avisa | bloqueia)
AUTONOMO: dict = {}  # E16-C: opções do trabalho autônomo (autonomo.PADRAO preenche o resto)
# Qual Docker: auto (o Desktop se estiver aberto, senão o Engine dentro do WSL) | desktop | wsl.
SANDBOX_MOTOR = "auto"
# E17: o Claude (Claude Code/Desktop) controla o Forja por MCP em /mcp. Desligado por padrão; as ações dele
# passam pelo modo de permissão abaixo, com aprovação no PC e no celular como qualquer outra.
MCP_SERVIDOR = False
MCP_PERMISSAO = "manual"
SANDBOX_WSL_DISTRO = ""  # distro WSL com o Docker Engine; vazio = a distro padrão do WSL

# type: ollama (API nativa, aceita num_ctx) | lmstudio (OpenAI + janela do modelo carregado) | openai
PROVIDERS = {
    "ollama": {"id": "ollama", "name": "Ollama", "type": "ollama",
               "url": os.getenv("OLLAMA_URL", "http://127.0.0.1:11434/v1"), "api_key": ""},
    "lmstudio": {"id": "lmstudio", "name": "LM Studio", "type": "lmstudio",
                 "url": os.getenv("LMSTUDIO_URL", "http://127.0.0.1:1234/v1"), "api_key": ""},
}

# IA local (llama.cpp + stable-diffusion.cpp rodando dentro do Forja)
LOCAL_PORT = int(os.getenv("FORJA_LOCAL_PORT", "8077"))   # porta do llama-server que o Forja sobe
LOCAL_CONFIG = Path(os.getenv("LOCAL_CONFIG") or DATA_DIR / "local.json")  # pastas e params por modelo
MODELS_DIR = Path(os.getenv("MODELS_DIR") or Path.home() / "Forja" / "modelos")
# Provedor fixo do modelo local. Reinjetado em settings.apply() para não sumir de quem já salvou provedores.
LOCAL_PROVIDER = {"id": "local", "name": "IA local (llama.cpp)", "type": "llamacpp",
                  "url": f"http://127.0.0.1:{LOCAL_PORT}/v1", "api_key": ""}

PERSONAL_MEMORY = True             # memória sobre o usuário (índice no prompt, corpo sob demanda)
PERSONAL_MEMORY_DIR = Path(os.getenv("PERSONAL_MEMORY_DIR") or DATA_DIR / "memoria")

DISABLED_TOOLS: set[str] = set()   # ferramentas desligadas na tela de Configurações
CUSTOM_INSTRUCTIONS = ""           # texto extra no fim do system prompt
AUTO_APPROVE_TOOLS: list[str] = []     # globs de nomes de ferramenta que dispensam aprovação
AUTO_APPROVE_COMMANDS: list[str] = []  # globs de comandos do run_command que dispensam aprovação
AUTO_REVIEW = False  # modo Automático com revisor: o modelo avalia o risco antes de pedir ao usuário
TRUSTED_HOOKS: list[str] = []          # pastas onde .forja/hooks.json tem permissão de rodar
PROJECT_MEMORY = True                  # ler/oferecer o arquivo de memória do projeto
PROJECT_MEMORY_FILE = "FORJA.md"
ENABLED_MODELS: dict[str, list[str]] = {}  # provedor -> modelos visíveis nos chats (ausente = todos)
SUBAGENTS: dict[str, dict] = {}            # "rapido"/"capaz" -> {"provider", "model"}
SUBAGENT_MAX_ITERATIONS = 15

# ------------------------------------------------------------------ Maestro
# A Maestro planeja, delega e verifica; os Workers implementam. O estado do projeto fica no SQLite
# (taskdb), nunca no contexto do modelo — é o que permite descarregar um modelo local e carregar
# outro entre tarefas sem perder o trabalho.
MAESTRO_MAX_ITERATIONS = int(os.getenv("MAESTRO_MAX_ITERATIONS", "500"))  # o freio real é max_attempts
MAESTRO_MAX_ATTEMPTS = int(os.getenv("MAESTRO_MAX_ATTEMPTS", "5"))        # tentativas por tarefa
MAX_WORKERS = 1                     # 1 = sequencial (Etapa 6 abre o paralelo)
MAESTRO_MODEL = {"provider": "", "model": ""}  # modelo padrão da Maestro; vazio = o do seletor do chat
# Workers especialistas: a Maestro escolhe pelo nome/quando no plano, e o roteador (subagents.rota)
# escolhe sozinho pelo tipo da tarefa e pelos arquivos. Sem modelo = não existe para a Maestro.
ESPECIALIDADES_PADRAO = [
    {"id": "logica", "nome": "Lógica e back-end",
     "quando": "algoritmos, regras de negócio, APIs, banco de dados, scripts", "provider": "", "model": ""},
    {"id": "frontend", "nome": "Frontend e aparência",
     "quando": "HTML, CSS, componentes de interface, layout, estilo, responsividade", "provider": "", "model": ""},
    {"id": "testes", "nome": "Testes", "quando": "escrever e corrigir testes automatizados",
     "provider": "", "model": ""},
    {"id": "docs", "nome": "Documentação", "quando": "README, guias, comentários e textos", "provider": "", "model": ""},
]
WORKER_ESPECIALIDADES: list[dict] = [dict(e) for e in ESPECIALIDADES_PADRAO]
MAESTRO_VISUAL = {"provider": "", "model": ""}
NUVEM_POR_PAPEL = {"explorador": False, "revisor": False, "visual": False}  # E4: opt-in por papel
CACHE_DISCO = True             # E4: salvar/restaurar o KV dos slots em DATA_DIR/kvcache
# Poda do histórico (compact.podar) quando a conversa passa de COMPACT_AT da janela: resultados antigos encurtados e
# raciocínio antigo fora, antes de gastar um resumo. Desligada: vai direto ao resumo. Vale no Agente e no Maestro.
PODA = False  # desligada por padrão (2026-12-08): no teste com o Qwen4 ela custou 3 de 9 lembranças antigas
CACHE_DISCO_GB = 4.0           # limite em disco (LRU); 0 desliga
DESCARREGAR_OCIOSO_MIN = 15    # descarrega o modelo local sem uso há N min; 0 = nunca
WORKERS_DO_MAESTRO = False  # Workers rodam no mesmo modelo da Maestro (sem troca, paralelo no mesmo servidor)  # modelo COM VISÃO que julga os prints (visual_review)
MAESTRO_BROWSER = True             # a Maestro valida entregas no navegador (browser_validate e browser_*)
MODEL_LIFECYCLE = "persistent"      # persistent | unload_after_task (Etapa 4)
# Janela mínima (por requisição) de um modelo LOCAL em cada papel. Abaixo disso a Maestro não cabe
# junto com o histórico e o Worker não cabe junto com o contrato e os arquivos — o servidor recusa o
# prompt no meio do trabalho. Modelo de nuvem fica de fora: a janela dele não é o usuário que escolhe.
MAESTRO_MIN_CTX = int(os.getenv("MAESTRO_MIN_CTX", "32768"))
WORKER_MIN_CTX = int(os.getenv("WORKER_MIN_CTX", "16384"))


# ------------------------------------------------------------------ tetos proporcionais à janela (E4)
# Os tetos de leitura e de saída foram pensados para 32k. Com 8k, um único resultado enchia a janela. Cada
# execução põe aqui a janela real do modelo (tokens); `teto` corta o padrão para uma fração dela.
import contextvars as _cv  # noqa: E402

JANELA: _cv.ContextVar[int | None] = _cv.ContextVar("forja_janela", default=None)
CHARS_POR_TOKEN = 3  # português e código ficam perto de 3 (o chars/4 subestima)
FATOR_TETOS = 1.0    # o perfil de hardware ajusta: Performance 1,5 · Balanced 1 · Low VRAM 0,7
PERFIL_HARDWARE = "auto"


def teto(padrao: int, fracao: float) -> int:
    """Teto em caracteres: o menor entre o padrão e `fracao` da janela real (sem janela conhecida, o padrão)."""
    janela = JANELA.get()
    if not janela:
        return padrao
    return max(min(padrao, 1_000), min(padrao, int(janela * fracao * CHARS_POR_TOKEN * FATOR_TETOS)))


def teto_linhas(padrao: int, fracao: float, chars_por_linha: int = 50) -> int:
    """O mesmo em linhas (read_file, tree)."""
    janela = JANELA.get()
    if not janela:
        return padrao
    return max(min(padrao, 50), min(padrao, int(janela * fracao * CHARS_POR_TOKEN * FATOR_TETOS / chars_por_linha)))
