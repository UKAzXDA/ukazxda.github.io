import http.server
import json
import os
import platform
import re
import shutil
import socketserver
import subprocess
import threading
import time
import urllib.error
import urllib.request
import webbrowser
import zipfile
from pathlib import Path

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
PORT = 8765

# Estado global em memória para acompanhar downloads em tempo real
PULL_JOBS: dict[str, dict] = {}
PULL_LOCK = threading.Lock()
CONFIG_FILE = Path(__file__).resolve().parent / "ollama_studio_config.json"


def normalize_backslashes(path_str: str) -> str:
    """Normaliza sequências de barras invertidas duplicadas para uma única barra invertida."""
    if not path_str:
        return ""
    return re.sub(r"\\{2,}", r"\\", path_str.strip())


def format_clean_path(path_like: str | Path) -> str:
    """Resolve caminhos de forma segura e remove barras invertidas duplicadas."""
    raw = str(path_like).strip().strip('"')
    if not raw:
        return ""
    normalized_raw = normalize_backslashes(raw)
    try:
        target = Path(normalized_raw).expanduser()
        resolved = os.path.normpath(str(target.resolve()))
    except Exception:
        resolved = os.path.normpath(normalized_raw)
    return normalize_backslashes(resolved)


def load_studio_config() -> dict:
    """Carrega configurações persistidas do Ollama Studio."""
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def save_studio_config(cfg: dict) -> None:
    """Salva configurações persistidas do Ollama Studio em disco."""
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def apply_persisted_models_dir() -> None:
    """Aplica o diretório de modelos salvo na configuração ao ambiente."""
    cfg = load_studio_config()
    custom_dir = format_clean_path(cfg.get("models_dir") or "")
    if custom_dir:
        os.environ["OLLAMA_MODELS"] = custom_dir


def set_models_directory(new_dir: str) -> str:
    """Define e persiste o diretório de modelos do Ollama com barras normalizadas."""
    cleaned = normalize_backslashes(new_dir.strip().strip('"'))
    if not cleaned:
        raise ValueError("Informe um caminho válido para o diretório dos modelos.")
    target = Path(cleaned).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    resolved = format_clean_path(target)

    os.environ["OLLAMA_MODELS"] = resolved
    if os.name == "nt":
        # Atualiza também a variável de usuário no Windows para novas instâncias do serviço/CLI
        try:
            subprocess.run(
                ["setx", "OLLAMA_MODELS", resolved],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        except Exception:
            pass

    cfg = load_studio_config()
    cfg["models_dir"] = resolved
    save_studio_config(cfg)
    return resolved


def restart_ollama_service() -> dict:
    """Reinicia o processo/serviço do Ollama de forma compatível com Windows e Unix."""
    actions_taken = []

    if os.name == "nt":
        # Encerra instâncias em execução do ollama.exe para reiniciar limpo
        kill_cmd = (
            "Get-Process -Name 'ollama' -ErrorAction SilentlyContinue | "
            "Stop-Process -Force -ErrorAction SilentlyContinue"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", kill_cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        actions_taken.append("instâncias anteriores encerradas")

        env = os.environ.copy()
        models_dir = format_clean_path(os.environ.get("OLLAMA_MODELS", ""))
        if models_dir:
            env["OLLAMA_MODELS"] = models_dir

        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen(
            ["ollama", "serve"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=creation_flags,
        )
        actions_taken.append("serviço 'ollama serve' iniciado")
    else:
        subprocess.run(["pkill", "-f", "ollama"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
        env = os.environ.copy()
        subprocess.Popen(
            ["ollama", "serve"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        actions_taken.append("serviço 'ollama serve' reiniciado")

    # Aguarda brevemente o Ollama voltar a responder
    for _ in range(15):
        time.sleep(0.5)
        code, _ = ollama_request("GET", "/api/tags")
        if code < 400:
            return {
                "ok": True,
                "message": f"Ollama reiniciado ({', '.join(actions_taken)}).",
                "models_dir": format_clean_path(get_ollama_models_dir()),
            }

    return {
        "ok": True,
        "message": f"Comando enviado ({', '.join(actions_taken)}). Aguarde alguns segundos se ainda estiver subindo.",
        "models_dir": format_clean_path(get_ollama_models_dir()),
    }


def detect_hardware_specs() -> dict:
    """Detecta automaticamente GPU, VRAM e RAM do sistema sem dependências externas."""
    gpu_name = "GPU não detectada (Modo CPU)"
    vram_total_gb = 0.0
    vram_free_gb = 0.0
    has_nvidia = False

    # 1. Tenta detectar GPU NVIDIA e VRAM via nvidia-smi
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        ).strip()
        if out:
            lines = [line.strip() for line in out.splitlines() if line.strip()]
            first = lines[0].split(",")
            if len(first) >= 3:
                gpu_name = first[0].strip()
                vram_total_gb = round(float(first[1].strip()) / 1024.0, 2)
                vram_free_gb = round(float(first[2].strip()) / 1024.0, 2)
                has_nvidia = True
    except Exception:
        pass

    # 2. Fallback para Windows (WMI / PowerShell) caso não tenha nvidia-smi (AMD/Intel)
    if not has_nvidia and os.name == "nt":
        try:
            ps_cmd = (
                "Get-CimInstance Win32_VideoController | "
                "Select-Object Name, AdapterRAM | ConvertTo-Json -Compress"
            )
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=4,
            ).strip()
            if out:
                gpus = json.loads(out)
                if isinstance(gpus, dict):
                    gpus = [gpus]
                best = max(gpus, key=lambda g: int(g.get("AdapterRAM") or 0))
                if best.get("Name"):
                    gpu_name = best["Name"]
                adapter_ram = int(best.get("AdapterRAM") or 0)
                if adapter_ram > 0:
                    vram_total_gb = round(adapter_ram / (1024 ** 3), 2)
                    vram_free_gb = round(vram_total_gb * 0.85, 2)
        except Exception:
            pass

    # 3. Detecta RAM Total e Disponível do Sistema (Windows / Linux / macOS)
    ram_total_gb = 8.0
    ram_free_gb = 4.0
    try:
        if os.name == "nt":
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            ram_total_gb = round(stat.ullTotalPhys / (1024 ** 3), 2)
            ram_free_gb = round(stat.ullAvailPhys / (1024 ** 3), 2)
        elif hasattr(os, "sysconf"):
            page_size = os.sysconf("SC_PAGE_SIZE")
            total_pages = os.sysconf("SC_PHYS_PAGES")
            avail_pages = os.sysconf("SC_AVPHYS_PAGES")
            ram_total_gb = round((page_size * total_pages) / (1024 ** 3), 2)
            ram_free_gb = round((page_size * avail_pages) / (1024 ** 3), 2)
    except Exception:
        pass

    # Reserva ~0.55 GB da VRAM para o sistema operacional e KV Cache mínimo
    safe_vram_model_gb = round(max(0.0, vram_total_gb - 0.55), 2)
    safe_total_hybrid_gb = round(safe_vram_model_gb + max(0.0, ram_free_gb - 1.5), 2)

    if safe_vram_model_gb >= 0.4:
        ideal_tip = f"Modelos até ~{safe_vram_model_gb:.1f} GB (100% GPU)"
    else:
        ideal_tip = f"Modo CPU/RAM até ~{max(1.0, ram_free_gb - 1.5):.1f} GB"

    cpu_name = (
        platform.processor().strip()
        or os.environ.get("PROCESSOR_IDENTIFIER", "").strip()
        or platform.machine().strip()
        or "CPU"
    )
    cpu_cores = os.cpu_count() or 1

    return {
        "os": platform.system(),
        "cpu_name": cpu_name,
        "cpu_cores": cpu_cores,
        "gpu_name": gpu_name,
        "has_gpu": vram_total_gb > 0,
        "vram_total_gb": vram_total_gb,
        "vram_free_gb": vram_free_gb,
        "safe_vram_model_gb": safe_vram_model_gb,
        "ram_total_gb": ram_total_gb,
        "ram_free_gb": ram_free_gb,
        "safe_total_hybrid_gb": safe_total_hybrid_gb,
        "ideal_tip": ideal_tip,
    }


# Catálogo completo e abrangente de modelos do Ollama
MODEL_CATALOG = [
    # --- Ultraleves (< 1 GB) ---
    {"name": "smollm2:135m", "size_gb": 0.14, "vram_tier": "4gb", "category": "Ultraleve", "desc": "Micro modelo ultrarrápido de 135M para testes e tarefas simples."},
    {"name": "smollm2:360m", "size_gb": 0.27, "vram_tier": "4gb", "category": "Ultraleve", "desc": "Micro modelo para classificação simples, extração e triagem."},
    {"name": "gemma3:270m", "size_gb": 0.29, "vram_tier": "4gb", "category": "Ultraleve", "desc": "O menor modelo de chat da família Gemma 3 (~290 MB)."},
    {"name": "qwen2.5:0.5b", "size_gb": 0.40, "vram_tier": "4gb", "category": "Ultraleve", "desc": "Mínimo consumo de VRAM possível (~398 MB)."},
    {"name": "qwen2.5-coder:0.5b", "size_gb": 0.40, "vram_tier": "4gb", "category": "Código", "desc": "Micro modelo de código ultrarrápido (~398 MB)."},
    {"name": "qwen3:0.6b", "size_gb": 0.52, "vram_tier": "4gb", "category": "Ultraleve", "desc": "Raciocínio básico super rápido (~520 MB)."},
    {"name": "qwen3.5:0.8b", "size_gb": 0.60, "vram_tier": "4gb", "category": "Ultraleve", "desc": "Ultraleve com suporte a visão e ferramentas (~600 MB)."},
    {"name": "tinyllama:1.1b", "size_gb": 0.64, "vram_tier": "4gb", "category": "Ultraleve", "desc": "Modelo compacto de 1.1B baseado na arquitetura Llama."},
    {"name": "gemma3:1b", "size_gb": 0.82, "vram_tier": "4gb", "category": "Ultraleve", "desc": "Muito competente para o tamanho minúsculo (~815 MB)."},

    # --- Leves (1 GB a 3.5 GB - Ideais para 4GB VRAM com folga para contexto) ---
    {"name": "qwen2.5-coder:1.5b", "size_gb": 1.0, "vram_tier": "4gb", "category": "Código", "desc": "Autocompletar e scripts rápidos de programação."},
    {"name": "qwen2.5:1.5b", "size_gb": 1.0, "vram_tier": "4gb", "category": "Geral & Visão", "desc": "Uso geral leve com resposta instantânea."},
    {"name": "deepseek-r1:1.5b", "size_gb": 1.1, "vram_tier": "4gb", "category": "Raciocínio", "desc": "Especializado em raciocínio passo a passo (chain-of-thought)."},
    {"name": "llama3.2:1b", "size_gb": 1.3, "vram_tier": "4gb", "category": "Geral & Visão", "desc": "Extremamente veloz para respostas curtas e automações."},
    {"name": "qwen3:1.7b", "size_gb": 1.4, "vram_tier": "4gb", "category": "Raciocínio", "desc": "Raciocínio rápido com folga de memória na placa."},
    {"name": "qwen3.5:2b", "size_gb": 1.6, "vram_tier": "4gb", "category": "Geral & Visão", "desc": "Uso geral moderno + visão deixando bastante VRAM livre para contexto."},
    {"name": "gemma2:2b", "size_gb": 1.6, "vram_tier": "4gb", "category": "Geral & Visão", "desc": "Clássico leve, estável e muito rápido para texto."},
    {"name": "granite3.1-dense:2b", "size_gb": 1.5, "vram_tier": "4gb", "category": "Geral & Visão", "desc": "Modelo empresarial compacto da IBM focado em RAG e confiabilidade."},
    {"name": "moondream:1.8b", "size_gb": 1.7, "vram_tier": "4gb", "category": "Visão & OCR", "desc": "Modelo leve dedicado a descrever, ler e interpretar imagens."},
    {"name": "smollm2:1.7b", "size_gb": 1.8, "vram_tier": "4gb", "category": "Geral & Visão", "desc": "Modelo compacto da Hugging Face otimizado para execução local rápida."},
    {"name": "bonsai-2:4b", "size_gb": 1.8, "vram_tier": "4gb", "category": "Geral & Visão", "desc": "Modelo ternário ultracompacto com suporte a visão."},
    {"name": "qwen2.5:3b", "size_gb": 1.9, "vram_tier": "4gb", "category": "Geral & Visão", "desc": "Ótimo modelo geral leve com bom suporte multilíngue."},
    {"name": "qwen2.5-coder:3b", "size_gb": 1.9, "vram_tier": "4gb", "category": "Código", "desc": "Excelente modelo leve específico para programação e código."},
    {"name": "llama3.2:3b", "size_gb": 2.0, "vram_tier": "4gb", "category": "Geral & Visão", "desc": "Modelo compacto da Meta com bom suporte a ferramentas e chat."},
    {"name": "ministral-3:3b", "size_gb": 2.1, "vram_tier": "4gb", "category": "Geral & Visão", "desc": "Modelo compacto da Mistral AI eficiente para tarefas gerais."},
    {"name": "opencoder:1.5b", "size_gb": 1.1, "vram_tier": "4gb", "category": "Código", "desc": "Modelo aberto compacto voltado à geração e edição de código."},
    {"name": "granite3.3:2b", "size_gb": 1.5, "vram_tier": "4gb", "category": "Raciocínio", "desc": "Versão compacta com suporte a raciocínio estruturado."},
    {"name": "phi3:mini", "size_gb": 2.2, "vram_tier": "4gb", "category": "Raciocínio", "desc": "Modelo compacto da Microsoft com forte base lógica e de código."},
    {"name": "gemma3:4b", "size_gb": 3.3, "vram_tier": "4gb", "category": "Visão & OCR", "desc": "Gemma 3 multimodal (texto e visão) com ótima qualidade geral."},

    # --- Embeddings (Vetores para RAG e Busca Semântica) ---
    {"name": "nomic-embed-text:latest", "size_gb": 0.27, "vram_tier": "4gb", "category": "Embedding", "desc": "Embedding clássico, rápido e super leve (~274 MB)."},
    {"name": "all-minilm:latest", "size_gb": 0.05, "vram_tier": "4gb", "category": "Embedding", "desc": "Embedding minúsculo (~45 MB) para similaridade semântica rápida."},
    {"name": "snowflake-arctic-embed:latest", "size_gb": 0.67, "vram_tier": "4gb", "category": "Embedding", "desc": "Modelo de embeddings focado em recuperação de informação (RAG)."},
    {"name": "mxbai-embed-large:latest", "size_gb": 0.67, "vram_tier": "4gb", "category": "Embedding", "desc": "Embedding de alta precisão para busca em documentos."},
    {"name": "bge-m3:latest", "size_gb": 1.2, "vram_tier": "4gb", "category": "Embedding", "desc": "Melhor modelo de embedding multilíngue (excelente em português)."},
    {"name": "embeddinggemma-2:latest", "size_gb": 1.2, "vram_tier": "4gb", "category": "Embedding", "desc": "Embeddings multimodais (texto, imagem e áudio) do Google."},
    {"name": "qwen3-embedding:0.6b", "size_gb": 0.64, "vram_tier": "4gb", "category": "Embedding", "desc": "Embeddings compactos da família Qwen 3 para busca e RAG."},
    {"name": "qwen3-embedding:4b", "size_gb": 2.5, "vram_tier": "4gb", "category": "Embedding", "desc": "Embeddings de alta qualidade da família Qwen 3."},

    # --- Médios (7B a 14B - Híbrido GPU + RAM do PC) ---
    {"name": "mistral:7b", "size_gb": 4.4, "vram_tier": "hibrido", "category": "Geral & Visão", "desc": "Clássico 7B versátil para escrita, resumo e instruções."},
    {"name": "qwen2.5-coder:7b", "size_gb": 4.7, "vram_tier": "hibrido", "category": "Código", "desc": "Excelente modelo de programação 7B para código e refatoração."},
    {"name": "deepseek-r1:7b", "size_gb": 4.7, "vram_tier": "hibrido", "category": "Raciocínio", "desc": "Raciocínio profundo 7B com etapas analíticas detalhadas."},
    {"name": "llama3.1:8b", "size_gb": 4.9, "vram_tier": "hibrido", "category": "Geral & Visão", "desc": "Referência 8B da Meta para chat, agentes e chamadas de função."},
    {"name": "deepseek-r1:8b", "size_gb": 4.9, "vram_tier": "hibrido", "category": "Raciocínio", "desc": "Raciocínio avançado 8B baseado na arquitetura Llama 3.1."},
    {"name": "qwen3:8b", "size_gb": 5.2, "vram_tier": "hibrido", "category": "Raciocínio", "desc": "Geração Qwen 3 de 8B com modo thinking e chat."},
    {"name": "qwen2.5:7b", "size_gb": 4.7, "vram_tier": "hibrido", "category": "Geral & Visão", "desc": "Modelo geral 7B equilibrado com forte desempenho multilíngue."},
    {"name": "granite3.1-dense:8b", "size_gb": 4.9, "vram_tier": "hibrido", "category": "Geral & Visão", "desc": "Modelo 8B da IBM otimizado para tarefas empresariais e RAG."},
    {"name": "opencoder:8b", "size_gb": 4.7, "vram_tier": "hibrido", "category": "Código", "desc": "Modelo aberto de 8B focado em geração e depuração de código."},
    {"name": "qwen3.5:9b", "size_gb": 5.6, "vram_tier": "hibrido", "category": "Geral & Visão", "desc": "Modelo multimodal de 9B com alta capacidade geral e visual."},
    {"name": "gemma2:9b", "size_gb": 5.4, "vram_tier": "hibrido", "category": "Geral & Visão", "desc": "Modelo 9B do Google com excelente qualidade textual e lógica."},
    {"name": "gemma3:12b", "size_gb": 8.1, "vram_tier": "hibrido", "category": "Visão & OCR", "desc": "Gemma 3 de 12B multimodal com forte compreensão geral e visual."},
    {"name": "gemma4:e2b", "size_gb": 7.2, "vram_tier": "hibrido", "category": "Geral & Visão", "desc": "Gemma 4 multimodal eficiente para uso local."},
    {"name": "phi4:14b", "size_gb": 9.1, "vram_tier": "hibrido", "category": "Raciocínio", "desc": "Modelo de 14B da Microsoft com destaque em matemática, lógica e código."},
    {"name": "qwen2.5-coder:14b", "size_gb": 9.0, "vram_tier": "hibrido", "category": "Código", "desc": "Programação avançada 14B para arquitetura e múltiplos arquivos."},
    {"name": "deepseek-r1:14b", "size_gb": 9.0, "vram_tier": "hibrido", "category": "Raciocínio", "desc": "Raciocínio complexo 14B com excelente relação custo-benefício."},
    {"name": "qwen3:14b", "size_gb": 9.3, "vram_tier": "hibrido", "category": "Raciocínio", "desc": "Qwen 3 de 14B com raciocínio aprofundado e suporte a ferramentas."},
    {"name": "mistral-small:24b", "size_gb": 14.3, "vram_tier": "hibrido", "category": "Geral & Visão", "desc": "Mistral Small de 24B voltado a instruções complexas e agentes."},

    # --- Pesados (20B+ - Exigem muita RAM / Workstation / Multi-GPU) ---
    {"name": "gpt-oss:20b", "size_gb": 14.0, "vram_tier": "pesado", "category": "Geral & Visão", "desc": "Modelo aberto de 20B (requer 24GB–32GB+ RAM/VRAM)."},
    {"name": "devstral:24b", "size_gb": 14.0, "vram_tier": "pesado", "category": "Código", "desc": "Agente de engenharia de software 24B para edição e exploração de repo."},
    {"name": "gemma3:27b", "size_gb": 17.4, "vram_tier": "pesado", "category": "Visão & OCR", "desc": "Gemma 3 de 27B multimodal de alta capacidade."},
    {"name": "gemma4:26b", "size_gb": 17.0, "vram_tier": "pesado", "category": "Geral & Visão", "desc": "Gemma 4 de 26B para cargas pesadas de texto e raciocínio."},
    {"name": "qwen3-coder:30b", "size_gb": 19.0, "vram_tier": "pesado", "category": "Código", "desc": "Modelo de 30B especializado em engenharia de software e código."},
    {"name": "qwen2.5-coder:32b", "size_gb": 19.8, "vram_tier": "pesado", "category": "Código", "desc": "Modelo denso de 32B altamente capaz para programação complexa."},
    {"name": "deepseek-r1:32b", "size_gb": 20.0, "vram_tier": "pesado", "category": "Raciocínio", "desc": "Raciocínio avançado de 32B para problemas complexos."},
    {"name": "qwen3:32b", "size_gb": 20.2, "vram_tier": "pesado", "category": "Raciocínio", "desc": "Qwen 3 denso de 32B para raciocínio profundo e geração extensa."},
    {"name": "command-r:35b", "size_gb": 20.4, "vram_tier": "pesado", "category": "Geral & Visão", "desc": "Modelo da Cohere de 35B voltado a RAG empresarial e síntese."},
    {"name": "llama3.3:70b", "size_gb": 42.5, "vram_tier": "pesado", "category": "Geral & Visão", "desc": "Modelo Llama 3.3 de 70B de altíssima capacidade geral (exige bastante RAM/VRAM)."},
    {"name": "deepseek-r1:70b", "size_gb": 42.5, "vram_tier": "pesado", "category": "Raciocínio", "desc": "Raciocínio de grande porte 70B para análises exigentes."},
]


def get_ollama_models_dir() -> Path:
    env_dir = format_clean_path(os.environ.get("OLLAMA_MODELS", ""))
    if env_dir:
        return Path(env_dir)
    return Path.home() / ".ollama" / "models"


def normalize_model_name(name: str) -> str:
    name = name.strip().lower().replace(" ", "-")
    if not name:
        return ""
    if ":" not in name:
        name = f"{name}:latest"
    return name


def parse_model_ref(full_name: str) -> tuple[str, str]:
    clean = normalize_model_name(full_name)
    repo, tag = clean.split(":", 1)
    if "/" not in repo:
        repo = f"library/{repo}"
    return repo, tag


def ollama_request(method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    url = f"{OLLAMA_HOST}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            raw = resp.read().decode("utf-8").strip()
            if not raw:
                return resp.status, {"ok": True}
            lines = [line for line in raw.splitlines() if line.strip()]
            last_obj = json.loads(lines[-1])
            return resp.status, last_obj
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(err_body)
            msg = err_json.get("error", err_body)
        except Exception:
            msg = err_body or str(e)
        return e.code, {"error": msg}
    except Exception as e:
        return 502, {"error": f"Falha ao conectar ao Ollama ({OLLAMA_HOST}): {e}"}


def _apply_pull_target_mode(model_name: str, target_mode: str) -> str:
    """
    Aplica o modo escolhido após o download:
    - 'auto': mantém o modelo original intacto (Ollama decide entre GPU/VRAM e CPU/RAM dinamicamente).
    - 'gpu' ou 'cpu': cria uma variante configurada com num_gpu=99 ou num_gpu=0.
    """
    clean_mode = (target_mode or "auto").strip().lower()
    if clean_mode not in ("gpu", "cpu"):
        return model_name

    repo, tag = parse_model_ref(model_name)
    short_repo = repo.removeprefix("library/")
    base_clean = re.sub(r"-(gpu|cpu|vram|ram)(-\d+k)?$", "", short_repo, flags=re.IGNORECASE)
    tuned_name = normalize_model_name(f"{base_clean}-{clean_mode}:{tag}")
    num_gpu = 99 if clean_mode == "gpu" else 0

    payload = {
        "model": tuned_name,
        "from": model_name,
        "parameters": {
            "num_gpu": num_gpu,
        },
        "stream": False,
    }
    code, data = ollama_request("POST", "/api/create", payload)
    if code >= 400 or "error" in data:
        raise RuntimeError(data.get("error", f"Falha ao aplicar modo {clean_mode.upper()}"))
    return tuned_name


def _run_pull_worker(model_name: str, target_mode: str = "auto"):
    """Executa o download via stream do /api/pull em segundo plano e atualiza o progresso."""
    url = f"{OLLAMA_HOST}/api/pull"
    payload = json.dumps({"model": model_name, "stream": True}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=3600) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    evt = json.loads(line)
                except Exception:
                    continue

                if "error" in evt:
                    with PULL_LOCK:
                        PULL_JOBS[model_name] = {
                            "model": model_name,
                            "status": "error",
                            "text": evt["error"],
                            "percent": 0,
                            "completed": 0,
                            "total": 0,
                        }
                    return

                status_txt = evt.get("status", "Baixando...")
                total = evt.get("total", 0) or 0
                completed = evt.get("completed", 0) or 0
                pct = int((completed / total) * 100) if total > 0 else (100 if status_txt == "success" else 0)

                with PULL_LOCK:
                    prev = PULL_JOBS.get(model_name, {})
                    if total == 0 and prev.get("percent", 0) > 0 and status_txt != "success":
                        pct = prev["percent"]
                    PULL_JOBS[model_name] = {
                        "model": model_name,
                        "status": "downloading",
                        "text": "Aplicando modo GPU/CPU..." if status_txt == "success" else status_txt,
                        "percent": 98 if status_txt == "success" and target_mode in ("gpu", "cpu") else pct,
                        "completed": completed,
                        "total": total,
                    }

        with PULL_LOCK:
            if PULL_JOBS.get(model_name, {}).get("status") == "error":
                return

        final_model_name = _apply_pull_target_mode(model_name, target_mode)
        final_label = (
            f"Instalado como {final_model_name}!"
            if final_model_name != model_name
            else "Instalado com sucesso (Original Ollama)!"
        )
        with PULL_LOCK:
            PULL_JOBS[model_name]["status"] = "done"
            PULL_JOBS[model_name]["percent"] = 100
            PULL_JOBS[model_name]["text"] = final_label

    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        try:
            msg = json.loads(err_body).get("error", err_body)
        except Exception:
            msg = err_body or str(e)
        with PULL_LOCK:
            PULL_JOBS[model_name] = {
                "model": model_name,
                "status": "error",
                "text": msg,
                "percent": 0,
                "completed": 0,
                "total": 0,
            }
    except Exception as e:
        with PULL_LOCK:
            PULL_JOBS[model_name] = {
                "model": model_name,
                "status": "error",
                "text": str(e),
                "percent": 0,
                "completed": 0,
                "total": 0,
            }


def start_pull_job(model_name: str, target_mode: str = "auto") -> dict:
    clean = normalize_model_name(model_name)
    mode = (target_mode or "auto").strip().lower()
    if mode not in ("auto", "gpu", "cpu"):
        mode = "auto"

    with PULL_LOCK:
        existing = PULL_JOBS.get(clean)
        if existing and existing.get("status") == "downloading":
            return existing
        job = {
            "model": clean,
            "mode": mode,
            "status": "downloading",
            "text": "Iniciando download...",
            "percent": 0,
            "completed": 0,
            "total": 0,
        }
        PULL_JOBS[clean] = job

    t = threading.Thread(target=_run_pull_worker, args=(clean, mode), daemon=True)
    t.start()
    return job


def list_installed_names() -> set[str]:
    code, data = ollama_request("GET", "/api/tags")
    if code >= 400:
        return set()
    return {m.get("name", "") for m in data.get("models", [])}


def export_model_zip(model_name: str, dest_dir: str) -> str:
    models_dir = get_ollama_models_dir()
    repo, tag = parse_model_ref(model_name)
    repo_parts = repo.split("/")
    manifest_path = models_dir / "manifests" / "registry.ollama.ai" / Path(*repo_parts) / tag

    if not manifest_path.exists():
        raise FileNotFoundError(f"Manifesto não encontrado em: {format_clean_path(manifest_path)}")

    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    digests = []
    if "config" in manifest_data and "digest" in manifest_data["config"]:
        digests.append(manifest_data["config"]["digest"])
    for layer in manifest_data.get("layers", []):
        if "digest" in layer:
            digests.append(layer["digest"])

    safe_filename = re.sub(r"[^a-zA-Z0-9._-]+", "_", model_name) + ".zip"
    clean_dest_dir = format_clean_path(dest_dir)
    out_dir = Path(clean_dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / safe_filename

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        meta = {
            "model_name": normalize_model_name(model_name),
            "repo": repo,
            "tag": tag,
        }
        zf.writestr("export_meta.json", json.dumps(meta, indent=2))
        zf.write(manifest_path, arcname=f"manifests/registry.ollama.ai/{repo}/{tag}")

        blobs_dir = models_dir / "blobs"
        for d in digests:
            blob_file = blobs_dir / d.replace(":", "-")
            if blob_file.exists():
                zf.write(blob_file, arcname=f"blobs/{blob_file.name}")

    return format_clean_path(zip_path)


def import_model_from_path(file_path: str, custom_name: str = "") -> str:
    cleaned_path = format_clean_path(file_path)
    src = Path(cleaned_path)
    if not src.exists():
        raise FileNotFoundError(f"Arquivo não encontrado: {cleaned_path}")

    if src.suffix.lower() == ".zip":
        models_dir = get_ollama_models_dir()
        with zipfile.ZipFile(src, "r") as zf:
            names = zf.namelist()
            if "export_meta.json" not in names:
                raise ValueError("ZIP inválido: 'export_meta.json' ausente.")
            meta = json.loads(zf.read("export_meta.json").decode("utf-8"))
            orig_name = meta.get("model_name", "")
            for member in names:
                if member == "export_meta.json":
                    continue
                target = models_dir / Path(member)
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as source_f, open(target, "wb") as out_f:
                    shutil.copyfileobj(source_f, out_f)

        final_name = normalize_model_name(custom_name) if custom_name.strip() else orig_name
        if custom_name.strip() and final_name != orig_name:
            code, data = ollama_request("POST", "/api/copy", {"source": orig_name, "destination": final_name})
            if code >= 400 or "error" in data:
                raise RuntimeError(data.get("error", "Erro ao renomear modelo importado"))
        return final_name

    if src.suffix.lower() == ".gguf":
        model_name = normalize_model_name(custom_name or src.stem)
        clean_gguf_path = format_clean_path(src)
        tmp_modelfile = src.parent / f".tmp_Modelfile_{src.stem}"
        tmp_modelfile.write_text(f'FROM "{clean_gguf_path}"\n', encoding="utf-8")
        try:
            payload = {
                "model": model_name,
                "modelfile": f'FROM "{clean_gguf_path}"\n',
                "stream": False,
            }
            code, data = ollama_request("POST", "/api/create", payload)
            if code >= 400 or "error" in data:
                raise RuntimeError(data.get("error", "Erro ao importar GGUF"))
            return model_name
        finally:
            if tmp_modelfile.exists():
                tmp_modelfile.unlink()

    raise ValueError("Formato não suportado. Use um pacote .zip exportado ou um arquivo .gguf.")


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Ollama Studio</title>
<style>
  :root {
    --bg: #f4f4f7;
    --card: #ffffff;
    --card-2: #f0f0f4;
    --text: #111113;
    --muted: #6e6e73;
    --line: rgba(60, 60, 67, 0.11);
    --blue: #007aff;
    --indigo: #5856d6;
    --green: #34c759;
    --orange: #ff9500;
    --red: #ff3b30;
    --pill: #e6e6eb;
    --shadow: 0 4px 18px rgba(0, 0, 0, 0.04);
  }

  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #08080a;
      --card: #161618;
      --card-2: #222225;
      --text: #f5f5f7;
      --muted: #8e8e93;
      --line: rgba(255, 255, 255, 0.09);
      --blue: #0a84ff;
      --indigo: #5e5ce6;
      --green: #30d158;
      --orange: #ff9f0a;
      --red: #ff453a;
      --pill: #26262a;
      --shadow: 0 10px 28px rgba(0, 0, 0, 0.35);
    }
  }

  * {
    box-sizing: border-box;
    -webkit-tap-highlight-color: transparent;
  }

  body {
    margin: 0;
    padding: 0 14px 72px;
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
  }

  .wrap {
    max-width: 820px;
    margin: 0 auto;
  }

  header {
    position: sticky;
    top: 0;
    z-index: 20;
    backdrop-filter: blur(20px);
    -webkit-backdrop-filter: blur(20px);
    background: rgba(244, 244, 247, 0.82);
    padding: 14px 0 10px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
  }

  @media (prefers-color-scheme: dark) {
    header {
      background: rgba(8, 8, 10, 0.82);
    }
  }

  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
  }

  .logo-box {
    width: 34px;
    height: 34px;
    border-radius: 10px;
    background: var(--blue);
    color: #fff;
    display: grid;
    place-items: center;
    flex-shrink: 0;
  }

  .title-row {
    display: flex;
    align-items: center;
    gap: 7px;
  }

  h1 {
    margin: 0;
    font-size: 20px;
    font-weight: 700;
    letter-spacing: -0.02em;
  }

  .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--green);
    flex-shrink: 0;
  }

  .dot.off {
    background: var(--red);
  }

  .path-chip {
    font-size: 11.5px;
    color: var(--muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 340px;
    display: flex;
    align-items: center;
    gap: 4px;
  }

  .top-bar {
    display: flex;
    align-items: center;
    gap: 6px;
  }

  .icon-btn, .btn {
    border: none;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    font-weight: 600;
    transition: transform 0.12s ease, opacity 0.15s ease, filter 0.15s ease;
    user-select: none;
  }

  .icon-btn {
    width: 36px;
    height: 36px;
    border-radius: 11px;
    background: var(--pill);
    color: var(--text);
  }

  .btn {
    height: 36px;
    padding: 0 13px;
    border-radius: 11px;
    font-size: 13px;
    background: var(--pill);
    color: var(--text);
  }

  .icon-btn:hover, .btn:hover { filter: brightness(0.96); }
  .icon-btn:active, .btn:active { transform: scale(0.94); }
  .icon-btn:disabled, .btn:disabled { opacity: 0.4; cursor: not-allowed; }

  .btn-blue { background: var(--blue); color: #fff; }
  .btn-indigo { background: rgba(88, 86, 214, 0.14); color: var(--indigo); }
  .btn-green { background: rgba(52, 199, 89, 0.15); color: var(--green); }
  .btn-orange { background: rgba(255, 149, 0, 0.15); color: var(--orange); }
  .btn-red { background: rgba(255, 59, 48, 0.14); color: var(--red); }

  svg.ic {
    width: 16px;
    height: 16px;
    stroke: currentColor;
    stroke-width: 2;
    fill: none;
    stroke-linecap: round;
    stroke-linejoin: round;
    flex-shrink: 0;
  }

  /* Faixa compacta de métricas com ícones */
  .metrics {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 8px;
    margin: 6px 0 12px;
  }

  @media (max-width: 640px) {
    .metrics { grid-template-columns: repeat(2, 1fr); }
    .path-chip { display: none; }
  }

  .metric {
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 14px;
    padding: 10px 12px;
    display: flex;
    align-items: center;
    gap: 9px;
    min-width: 0;
  }

  .metric-ic {
    width: 30px;
    height: 30px;
    border-radius: 9px;
    background: var(--card-2);
    color: var(--blue);
    display: grid;
    place-items: center;
    flex-shrink: 0;
  }

  .metric-meta {
    min-width: 0;
  }

  .metric-k {
    font-size: 10.5px;
    font-weight: 700;
    color: var(--muted);
    letter-spacing: 0.03em;
  }

  .metric-v {
    font-size: 13px;
    font-weight: 700;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  /* Abas minimalistas */
  .tabs {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 4px;
    background: var(--pill);
    padding: 3px;
    border-radius: 13px;
    margin-bottom: 12px;
  }

  .tabs button {
    border: none;
    background: transparent;
    color: var(--muted);
    height: 34px;
    border-radius: 10px;
    font-size: 13px;
    font-weight: 700;
    cursor: pointer;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    transition: all 0.15s ease;
  }

  .tabs button.active {
    background: var(--card);
    color: var(--text);
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.1);
  }

  .count-pill {
    font-size: 11px;
    padding: 1px 7px;
    border-radius: 999px;
    background: var(--card-2);
    color: var(--text);
  }

  /* Lista limpa */
  .list-card {
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 16px;
    overflow: hidden;
    box-shadow: var(--shadow);
  }

  .row {
    padding: 12px 14px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    border-bottom: 1px solid var(--line);
    flex-wrap: wrap;
  }

  .row:last-child { border-bottom: none; }

  .row-main {
    display: flex;
    flex-direction: column;
    gap: 5px;
    min-width: 0;
    flex: 1;
  }

  .row-title {
    font-size: 15px;
    font-weight: 700;
    letter-spacing: -0.01em;
    display: flex;
    align-items: center;
    gap: 7px;
    flex-wrap: wrap;
  }

  .chips {
    display: flex;
    align-items: center;
    gap: 5px;
    flex-wrap: wrap;
  }

  .chip {
    font-size: 11px;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 999px;
    background: var(--card-2);
    color: var(--muted);
    display: inline-flex;
    align-items: center;
    gap: 4px;
  }

  .chip.gpu { background: rgba(52, 199, 89, 0.14); color: var(--green); }
  .chip.cpu { background: rgba(255, 149, 0, 0.14); color: var(--orange); }
  .chip.heavy { background: rgba(255, 59, 48, 0.14); color: var(--red); }
  .chip.run { background: rgba(0, 122, 255, 0.14); color: var(--blue); }

  .row-actions {
    display: flex;
    align-items: center;
    gap: 5px;
    flex-wrap: wrap;
  }

  /* Controles do catálogo */
  .toolbar {
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 16px;
    padding: 11px;
    margin-bottom: 12px;
    display: flex;
    flex-direction: column;
    gap: 9px;
    box-shadow: var(--shadow);
  }

  .toolbar-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }

  .mode-group {
    display: inline-flex;
    background: var(--card-2);
    padding: 3px;
    border-radius: 11px;
    gap: 3px;
  }

  .mode-btn {
    border: none;
    background: transparent;
    color: var(--muted);
    height: 28px;
    padding: 0 10px;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 700;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }

  .mode-btn.on-auto { background: var(--blue); color: #fff; }
  .mode-btn.on-gpu { background: var(--green); color: #fff; }
  .mode-btn.on-cpu { background: var(--orange); color: #fff; }

  .search-box {
    display: flex;
    gap: 6px;
  }

  .search-box input {
    flex: 1;
    height: 36px;
    padding: 0 12px;
    border-radius: 11px;
    border: 1px solid var(--line);
    background: var(--card-2);
    color: var(--text);
    font-size: 13.5px;
    outline: none;
  }

  .search-box input:focus { border-color: var(--blue); }

  /* Progresso compacto */
  .prog {
    width: 100%;
    margin-top: 4px;
  }

  .prog-top {
    display: flex;
    justify-content: space-between;
    font-size: 11px;
    font-weight: 600;
    color: var(--muted);
    margin-bottom: 4px;
  }

  .track {
    height: 6px;
    border-radius: 999px;
    background: var(--pill);
    overflow: hidden;
  }

  .fill {
    height: 100%;
    border-radius: 999px;
    background: var(--blue);
    transition: width 0.25s ease, background 0.25s ease;
  }

  /* Barra de ações em lote */
  .batch-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 12px;
    margin-bottom: 10px;
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 14px;
    flex-wrap: wrap;
    box-shadow: var(--shadow);
  }

  .batch-left, .batch-right {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }

  .chk-box {
    width: 18px;
    height: 18px;
    accent-color: var(--blue);
    cursor: pointer;
    flex-shrink: 0;
  }

  /* Modal minimalista */
  .overlay {
    position: fixed;
    inset: 0;
    background: rgba(0, 0, 0, 0.45);
    backdrop-filter: blur(8px);
    display: none;
    align-items: center;
    justify-content: center;
    padding: 14px;
    z-index: 60;
  }

  .overlay.open { display: flex; }

  .sheet {
    width: 100%;
    max-width: 440px;
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 20px;
    padding: 18px;
    box-shadow: 0 24px 60px rgba(0, 0, 0, 0.45);
    max-height: 90vh;
    overflow-y: auto;
  }

  .sheet-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 12px;
  }

  .sheet-title {
    font-size: 17px;
    font-weight: 700;
    display: flex;
    align-items: center;
    gap: 7px;
  }

  .sheet-sub {
    font-size: 12.5px;
    color: var(--muted);
    margin: -6px 0 12px;
    word-break: break-all;
  }

  .field { margin-bottom: 12px; }

  .field label {
    display: flex;
    align-items: center;
    gap: 5px;
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
    color: var(--muted);
    margin-bottom: 5px;
  }

  .field input, .field select {
    width: 100%;
    height: 38px;
    padding: 0 12px;
    border-radius: 11px;
    border: 1px solid var(--line);
    background: var(--card-2);
    color: var(--text);
    font-size: 13.5px;
    outline: none;
  }

  .field input:focus, .field select:focus { border-color: var(--blue); }

  .seg {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 3px;
    background: var(--card-2);
    padding: 3px;
    border-radius: 11px;
  }

  .seg button {
    border: none;
    height: 32px;
    border-radius: 8px;
    background: transparent;
    color: var(--text);
    font-size: 12.5px;
    font-weight: 600;
    cursor: pointer;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 5px;
  }

  .seg button.active {
    background: var(--card);
    box-shadow: 0 2px 6px rgba(0,0,0,0.12);
  }

  .est-box {
    background: var(--card-2);
    border-radius: 12px;
    padding: 10px 12px;
    margin-bottom: 12px;
    font-size: 12px;
  }

  .est-row {
    display: flex;
    justify-content: space-between;
    margin-bottom: 6px;
    font-weight: 600;
  }

  .est-msg {
    margin-top: 6px;
    font-weight: 600;
    font-size: 11.5px;
  }

  .sheet-foot {
    display: flex;
    justify-content: flex-end;
    gap: 6px;
    margin-top: 14px;
    flex-wrap: wrap;
  }

  .toast {
    position: fixed;
    bottom: 20px;
    left: 50%;
    transform: translateX(-50%) translateY(16px);
    background: var(--card);
    color: var(--text);
    border: 1px solid var(--line);
    padding: 10px 16px;
    border-radius: 999px;
    font-size: 13px;
    font-weight: 600;
    box-shadow: 0 12px 30px rgba(0, 0, 0, 0.28);
    opacity: 0;
    pointer-events: none;
    transition: opacity 0.2s ease, transform 0.2s ease;
    z-index: 100;
    max-width: 92vw;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .toast.show {
    opacity: 1;
    transform: translateX(-50%) translateY(0);
  }

  .empty {
    padding: 28px 14px;
    text-align: center;
    color: var(--muted);
    font-size: 13.5px;
  }

  .hidden { display: none !important; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <div class="logo-box" title="Ollama Studio">
        <svg class="ic" viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="16" rx="4"/><circle cx="9.5" cy="11" r="1.2" fill="currentColor" stroke="none"/><circle cx="14.5" cy="11" r="1.2" fill="currentColor" stroke="none"/><path d="M9.5 15.5c1.3 1.2 3.7 1.2 5 0"/></svg>
      </div>
      <div style="min-width:0;">
        <div class="title-row">
          <h1>Ollama Studio</h1>
          <span class="dot" id="statusDot" title="Status"></span>
        </div>
        <div class="path-chip" id="modelsDirChip" title="Diretório de modelos">
          <svg class="ic" style="width:12px;height:12px;" viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>
          <span id="modelsDirText">~/.ollama/models</span>
        </div>
      </div>
    </div>

    <div class="top-bar">
      <button class="icon-btn btn-orange" onclick="restartOllama()" title="Reiniciar Ollama" aria-label="Reiniciar Ollama">
        <svg class="ic" viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>
      </button>
      <button class="icon-btn" onclick="openConfigModal()" title="Diretório e Configurações" aria-label="Configurações">
        <svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
      </button>
      <button class="icon-btn btn-indigo" onclick="openImportModal()" title="Importar .zip ou .gguf" aria-label="Importar">
        <svg class="ic" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
      </button>
      <button class="icon-btn btn-blue" onclick="loadAll()" title="Atualizar" aria-label="Atualizar">
        <svg class="ic" viewBox="0 0 24 24"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
      </button>
    </div>
  </header>

  <section class="metrics">
    <div class="metric" title="GPU">
      <div class="metric-ic">
        <svg class="ic" viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 1v3M15 1v3M9 20v3M15 20v3M1 9h3M1 15h3M20 9h3M20 15h3"/></svg>
      </div>
      <div class="metric-meta">
        <div class="metric-k">GPU</div>
        <div class="metric-v" id="hwGpuName">...</div>
      </div>
    </div>

    <div class="metric" title="VRAM Livre / Total">
      <div class="metric-ic" style="color:var(--green);">
        <svg class="ic" viewBox="0 0 24 24"><rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10v4M10 10v4M14 10v4"/></svg>
      </div>
      <div class="metric-meta">
        <div class="metric-k">VRAM</div>
        <div class="metric-v" id="hwVramText">-- / --</div>
      </div>
    </div>

    <div class="metric" title="RAM Livre / Total">
      <div class="metric-ic" style="color:var(--orange);">
        <svg class="ic" viewBox="0 0 24 24"><path d="M4 7h16v10H4z"/><path d="M8 7V5M12 7V5M16 7V5M8 17v2M12 17v2M16 17v2"/></svg>
      </div>
      <div class="metric-meta">
        <div class="metric-k">RAM</div>
        <div class="metric-v" id="hwRamText">-- / --</div>
      </div>
    </div>

    <div class="metric" title="CPU">
      <div class="metric-ic" style="color:var(--indigo);">
        <svg class="ic" viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 1v3M15 1v3M9 20v3M15 20v3M1 9h3M1 15h3M20 9h3M20 15h3"/></svg>
      </div>
      <div class="metric-meta">
        <div class="metric-k">CPU</div>
        <div class="metric-v" id="hwCpuText">...</div>
      </div>
    </div>
  </section>

  <nav class="tabs">
    <button id="tabInstalledBtn" class="active" onclick="switchTab('installed')">
      <svg class="ic" viewBox="0 0 24 24"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/></svg>
      <span>Locais</span>
      <span class="count-pill" id="tabInstalledCount">0</span>
    </button>
    <button id="tabCatalogBtn" onclick="switchTab('catalog')">
      <svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="16"/><line x1="8" y1="12" x2="16" y2="12"/></svg>
      <span>Catálogo</span>
      <span class="count-pill" id="catalogCount">0</span>
    </button>
  </nav>

  <div id="viewInstalled">
    <div class="batch-bar" id="installedBatchBar">
      <div class="batch-left">
        <input type="checkbox" class="chk-box" id="chkAllInstalled" onchange="toggleSelectAllInstalled(this.checked)" title="Selecionar todos" />
        <span class="count-pill" id="selInstalledCount">0</span>
      </div>
      <div class="batch-right">
        <button class="btn btn-indigo" id="btnBatchExport" onclick="openBatchExportModal()" disabled title="Exportar selecionados (.zip)">
          <svg class="ic" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
          <span id="lblBatchExport">0</span>
        </button>
        <button class="btn btn-red" id="btnBatchDelete" onclick="openBatchDeleteModal()" disabled title="Excluir selecionados">
          <svg class="ic" viewBox="0 0 24 24"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>
          <span id="lblBatchDelete">0</span>
        </button>
      </div>
    </div>
    <div class="list-card" id="modelsList">
      <div class="empty">...</div>
    </div>
  </div>

  <div id="viewCatalog" class="hidden">
    <div class="toolbar">
      <div class="toolbar-top">
        <div class="mode-group" id="pullModePills">
          <button type="button" class="mode-btn on-auto" data-pullmode="auto" onclick="setPullMode('auto')" title="Auto GPU/CPU">
            <svg class="ic" style="width:13px;height:13px;" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2"/></svg>
            Auto
          </button>
          <button type="button" class="mode-btn" data-pullmode="gpu" onclick="setPullMode('gpu')" title="Forçar GPU / VRAM">
            <svg class="ic" style="width:13px;height:13px;" viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>
            GPU
          </button>
          <button type="button" class="mode-btn" data-pullmode="cpu" onclick="setPullMode('cpu')" title="Forçar CPU / RAM">
            <svg class="ic" style="width:13px;height:13px;" viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="16" rx="2"/></svg>
            CPU
          </button>
        </div>
      </div>

      <div class="search-box">
        <input id="catalogSearch" type="text" placeholder="Buscar nome, GB ou tag (ex: qwen3.5:4b)..." oninput="renderCatalog()" onkeydown="if(event.key==='Enter') pullCustomInput()" />
        <button class="btn btn-blue" onclick="pullCustomInput()" title="Baixar tag">
          <svg class="ic" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
        </button>
      </div>
    </div>

    <div class="batch-bar" id="catalogBatchBar">
      <div class="batch-left">
        <input type="checkbox" class="chk-box" id="chkAllCatalog" onchange="toggleSelectAllCatalog(this.checked)" title="Selecionar filtrados" />
        <span class="count-pill" id="selCatalogCount">0</span>
      </div>
      <div class="batch-right">
        <button class="btn btn-blue" id="btnBatchPull" onclick="pullSelectedCatalog()" disabled title="Baixar selecionados">
          <svg class="ic" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
          <span id="lblBatchPull">0</span>
        </button>
      </div>
    </div>

    <div class="list-card" id="catalogList">
      <div class="empty">...</div>
    </div>
  </div>
</div>

<div class="overlay" id="modalOverlay" onclick="if(event.target===this) closeModal()">
  <div class="sheet" id="modalContent"></div>
</div>

<div class="toast" id="toast"></div>

<script>
  let hwSpecs = {
    gpu_name: "CPU",
    has_gpu: false,
    vram_total_gb: 0,
    vram_free_gb: 0,
    safe_vram_model_gb: 0,
    ram_total_gb: 8,
    ram_free_gb: 4,
    safe_total_hybrid_gb: 4,
    ideal_tip: "--"
  };
  let modelsData = [];
  let runningMap = {};
  let catalogData = [];
  let pullJobs = {};
  let defaultExportDir = "";
  let currentTab = "installed";
  let pullMode = "auto";
  let pullPollTimer = null;
  let selectedInstalled = new Set();
  let selectedCatalog = new Set();
  let lastFilteredCatalog = [];

  const IC = {
    sliders: `<svg class="ic" viewBox="0 0 24 24"><line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/></svg>`,
    copy: `<svg class="ic" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`,
    edit: `<svg class="ic" viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>`,
    export: `<svg class="ic" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>`,
    trash: `<svg class="ic" viewBox="0 0 24 24"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>`,
    download: `<svg class="ic" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>`,
    check: `<svg class="ic" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg>`,
    close: `<svg class="ic" viewBox="0 0 24 24"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`,
    gpu: `<svg class="ic" style="width:12px;height:12px;" viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>`,
    cpu: `<svg class="ic" style="width:12px;height:12px;" viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="16" rx="2"/></svg>`,
    zap: `<svg class="ic" style="width:12px;height:12px;" viewBox="0 0 24 24"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>`
  };

  function normalizePathDisplay(p) {
    return String(p || "").replace(/\\{2,}/g, "\\").trim();
  }

  function setPullMode(mode) {
    pullMode = mode;
    document.querySelectorAll("#pullModePills .mode-btn").forEach(btn => {
      const m = btn.dataset.pullmode;
      btn.classList.remove("on-auto", "on-gpu", "on-cpu");
      if (m === mode) btn.classList.add(`on-${mode}`);
    });
  }

  function showToast(msg) {
    const t = document.getElementById("toast");
    t.textContent = msg;
    t.classList.add("show");
    clearTimeout(window._toastTimer);
    window._toastTimer = setTimeout(() => t.classList.remove("show"), 3200);
  }

  function formatBytes(bytes) {
    if (!bytes && bytes !== 0) return "";
    const gb = bytes / (1024 ** 3);
    if (gb >= 1) return `${gb.toFixed(2)} GB`;
    return `${Math.round(bytes / (1024 ** 2))} MB`;
  }

  function openModal(html) {
    document.getElementById("modalContent").innerHTML = html;
    document.getElementById("modalOverlay").classList.add("open");
  }

  function closeModal() {
    document.getElementById("modalOverlay").classList.remove("open");
  }

  function switchTab(tab) {
    currentTab = tab;
    document.getElementById("tabInstalledBtn").classList.toggle("active", tab === "installed");
    document.getElementById("tabCatalogBtn").classList.toggle("active", tab === "catalog");
    document.getElementById("viewInstalled").classList.toggle("hidden", tab !== "installed");
    document.getElementById("viewCatalog").classList.toggle("hidden", tab !== "catalog");
    if (tab === "catalog") renderCatalog();
  }

  async function api(path, method = "GET", body = null) {
    const opts = { method, headers: { "Content-Type": "application/json" } };
    if (body) opts.body = JSON.stringify(body);
    const res = await fetch(path, opts);
    const data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  async function loadAll() {
    const dot = document.getElementById("statusDot");
    try {
      const [tagsRes, psRes, infoRes, catRes] = await Promise.all([
        api("/api/tags"),
        api("/api/ps").catch(() => ({ models: [] })),
        api("/api/info").catch(() => ({})),
        api("/api/catalog").catch(() => ({ catalog: [], jobs: {} }))
      ]);
      modelsData = tagsRes.models || [];
      catalogData = catRes.catalog || [];
      pullJobs = catRes.jobs || {};

      if (infoRes.hardware) {
        hwSpecs = infoRes.hardware;
        document.getElementById("hwGpuName").textContent = hwSpecs.gpu_name;
        document.getElementById("hwGpuName").title = hwSpecs.gpu_name;
        document.getElementById("hwVramText").textContent = hwSpecs.has_gpu
          ? `${hwSpecs.vram_free_gb.toFixed(1)} / ${hwSpecs.vram_total_gb.toFixed(1)}G`
          : "0G";
        document.getElementById("hwRamText").textContent =
          `${hwSpecs.ram_free_gb.toFixed(1)} / ${hwSpecs.ram_total_gb.toFixed(1)}G`;
        const cpuCores = hwSpecs.cpu_cores || 1;
        const cpuLabel = `${cpuCores}c · ${hwSpecs.cpu_name || "CPU"}`;
        document.getElementById("hwCpuText").textContent = cpuLabel;
        document.getElementById("hwCpuText").title = `${hwSpecs.cpu_name || "CPU"} (${cpuCores} núcleos)`;
      }

      if (infoRes.models_dir) {
        const cleanDir = normalizePathDisplay(infoRes.models_dir);
        document.getElementById("modelsDirText").textContent = cleanDir;
        document.getElementById("modelsDirChip").title = cleanDir;
      }
      if (infoRes.default_export_dir) {
        defaultExportDir = normalizePathDisplay(infoRes.default_export_dir);
      }

      runningMap = {};
      for (const m of (psRes.models || [])) {
        const sizeVram = m.size_vram || 0;
        const sizeTotal = m.size || 1;
        runningMap[m.name] = {
          pctGpu: Math.round((sizeVram / sizeTotal) * 100),
          vramStr: formatBytes(sizeVram)
        };
      }

      dot.classList.remove("off");
      renderModels();
      renderCatalog();
      ensurePullPolling();
    } catch (err) {
      dot.classList.add("off");
      document.getElementById("modelsList").innerHTML = `<div class="empty">${escapeHtml(err.message)}</div>`;
    }
  }

  function classifyModelForHardware(sizeGb) {
    if (hwSpecs.has_gpu && sizeGb <= hwSpecs.safe_vram_model_gb) return "gpu100";
    if (sizeGb <= hwSpecs.safe_total_hybrid_gb) return "hibrido";
    return "pesado";
  }

  function renderModels() {
    const list = document.getElementById("modelsList");
    document.getElementById("tabInstalledCount").textContent = modelsData.length;

    const validNames = new Set(modelsData.map(m => m.name));
    selectedInstalled = new Set([...selectedInstalled].filter(n => validNames.has(n)));
    updateInstalledBatchUI();

    if (!modelsData.length) {
      list.innerHTML = `<div class="empty">—</div>`;
      return;
    }

    list.innerHTML = modelsData.map(m => {
      const name = m.name;
      const isSel = selectedInstalled.has(name);
      const run = runningMap[name];
      const lower = name.toLowerCase();

      let modeChip = `<span class="chip">${IC.zap} Auto</span>`;
      if (lower.includes("-gpu") || lower.includes("-vram")) {
        modeChip = `<span class="chip gpu">${IC.gpu} GPU</span>`;
      } else if (lower.includes("-cpu") || lower.includes("-ram")) {
        modeChip = `<span class="chip cpu">${IC.cpu} CPU</span>`;
      }

      const runChip = run
        ? `<span class="chip run">${run.pctGpu}% · ${run.vramStr}</span>`
        : "";

      return `
        <div class="row">
          <div class="row-main">
            <div class="row-title">
              <input type="checkbox" class="chk-box" ${isSel ? "checked" : ""} onchange="toggleSelectInstalled('${escapeAttr(name)}', this.checked)" />
              <span>${escapeHtml(name)}</span>
            </div>
            <div class="chips">
              <span class="chip">${formatBytes(m.size)}</span>
              ${modeChip}
              ${runChip}
            </div>
          </div>
          <div class="row-actions">
            <button class="icon-btn btn-green" onclick="openTuneModal('${escapeAttr(name)}', ${m.size || 0})" title="GPU / CPU / Contexto K">${IC.sliders}</button>
            <button class="icon-btn" onclick="openCopyModal('${escapeAttr(name)}')" title="Copiar">${IC.copy}</button>
            <button class="icon-btn btn-orange" onclick="openRenameModal('${escapeAttr(name)}')" title="Renomear">${IC.edit}</button>
            <button class="icon-btn btn-indigo" onclick="openExportModal('${escapeAttr(name)}')" title="Exportar ZIP">${IC.export}</button>
            <button class="icon-btn btn-red" onclick="openDeleteModal('${escapeAttr(name)}')" title="Excluir">${IC.trash}</button>
          </div>
        </div>
      `;
    }).join("");
  }

  function renderCatalog() {
    const list = document.getElementById("catalogList");
    const q = (document.getElementById("catalogSearch").value || "").trim().toLowerCase();
    const installedSet = new Set(modelsData.map(m => m.name.toLowerCase()));

    const filtered = catalogData.filter(item => {
      if (q) {
        const hay = `${item.name} ${item.size_gb} ${item.size_gb}gb ${item.category} ${item.desc || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    lastFilteredCatalog = filtered;
    document.getElementById("catalogCount").textContent = filtered.length;
    updateCatalogBatchUI();

    if (!filtered.length) {
      const btn = q
        ? `<button class="btn btn-blue" onclick="pullModel('${escapeAttr(q)}')">${IC.download} <span>${escapeHtml(q)}</span></button>`
        : `<span>—</span>`;
      list.innerHTML = `<div class="empty">${btn}</div>`;
      return;
    }

    list.innerHTML = filtered.map(item => {
      const name = item.name;
      const isInstalled = installedSet.has(name.toLowerCase());
      const isSel = selectedCatalog.has(name);
      const job = pullJobs[name.toLowerCase()] || pullJobs[name];
      const tier = classifyModelForHardware(item.size_gb);

      let tierChip = `<span class="chip gpu">${IC.gpu} GPU</span>`;
      if (tier === "hibrido") tierChip = `<span class="chip cpu">${IC.cpu} Híbrido</span>`;
      else if (tier === "pesado") tierChip = `<span class="chip heavy">${IC.zap} Pesado</span>`;

      let rightCtrl = "";
      let progHtml = "";

      if (job && job.status === "downloading") {
        rightCtrl = `<button class="btn" disabled>${job.percent}%</button>`;
        const sz = job.total > 0 ? `${formatBytes(job.completed)} / ${formatBytes(job.total)}` : `${job.percent}%`;
        progHtml = `
          <div class="prog">
            <div class="prog-top">
              <span>${escapeHtml(job.text)}</span>
              <span>${sz}</span>
            </div>
            <div class="track"><div class="fill" style="width:${job.percent}%;"></div></div>
          </div>
        `;
      } else if (isInstalled) {
        rightCtrl = `<button class="icon-btn btn-green" disabled title="Instalado">${IC.check}</button>`;
      } else {
        rightCtrl = `
          <button class="btn btn-blue" onclick="pullModel('${escapeAttr(name)}')" title="Baixar ${item.size_gb} GB">
            ${IC.download}
            <span>${item.size_gb}G</span>
          </button>
        `;
        if (job && job.status === "error") {
          progHtml = `<div style="font-size:11.5px;color:var(--red);font-weight:600;">${escapeHtml(job.text)}</div>`;
        }
      }

      return `
        <div class="row">
          <div class="row-main">
            <div class="row-title">
              <input type="checkbox" class="chk-box" ${isSel ? "checked" : ""} onchange="toggleSelectCatalog('${escapeAttr(name)}', this.checked)" />
              <span>${escapeHtml(name)}</span>
            </div>
            <div class="chips">
              <span class="chip">${item.size_gb} GB</span>
              <span class="chip">${escapeHtml(item.category)}</span>
              ${tierChip}
            </div>
          </div>
          <div class="row-actions">${rightCtrl}</div>
          ${progHtml}
        </div>
      `;
    }).join("");
  }

  async function pullModel(name) {
    if (!name) return;
    showToast(`${name} (${pullMode.toUpperCase()})`);
    try {
      const res = await api("/api/pull", "POST", { name, mode: pullMode });
      pullJobs[res.job.model] = res.job;
      renderCatalog();
      ensurePullPolling();
    } catch (e) {
      showToast(e.message);
    }
  }

  function pullCustomInput() {
    const val = (document.getElementById("catalogSearch").value || "").trim();
    if (!val) return showToast("Tag vazia");
    pullModel(val);
  }

  /* SELEÇÃO MÚLTIPLA E AÇÕES EM LOTE */
  function toggleSelectInstalled(name, checked) {
    if (checked) selectedInstalled.add(name);
    else selectedInstalled.delete(name);
    updateInstalledBatchUI();
  }

  function toggleSelectAllInstalled(checked) {
    if (checked) {
      modelsData.forEach(m => selectedInstalled.add(m.name));
    } else {
      selectedInstalled.clear();
    }
    renderModels();
  }

  function updateInstalledBatchUI() {
    const cnt = selectedInstalled.size;
    const cntEl = document.getElementById("selInstalledCount");
    const chkAll = document.getElementById("chkAllInstalled");
    const btnExp = document.getElementById("btnBatchExport");
    const btnDel = document.getElementById("btnBatchDelete");
    const lblExp = document.getElementById("lblBatchExport");
    const lblDel = document.getElementById("lblBatchDelete");

    if (cntEl) cntEl.textContent = cnt;
    if (lblExp) lblExp.textContent = cnt;
    if (lblDel) lblDel.textContent = cnt;
    if (btnExp) btnExp.disabled = cnt === 0;
    if (btnDel) btnDel.disabled = cnt === 0;
    if (chkAll) {
      chkAll.checked = modelsData.length > 0 && cnt === modelsData.length;
      chkAll.indeterminate = cnt > 0 && cnt < modelsData.length;
    }
  }

  function toggleSelectCatalog(name, checked) {
    if (checked) selectedCatalog.add(name);
    else selectedCatalog.delete(name);
    updateCatalogBatchUI();
  }

  function toggleSelectAllCatalog(checked) {
    if (checked) {
      lastFilteredCatalog.forEach(item => selectedCatalog.add(item.name));
    } else {
      lastFilteredCatalog.forEach(item => selectedCatalog.delete(item.name));
    }
    renderCatalog();
  }

  function updateCatalogBatchUI() {
    const cnt = selectedCatalog.size;
    const cntEl = document.getElementById("selCatalogCount");
    const chkAll = document.getElementById("chkAllCatalog");
    const btnPull = document.getElementById("btnBatchPull");
    const lblPull = document.getElementById("lblBatchPull");

    if (cntEl) cntEl.textContent = cnt;
    if (lblPull) lblPull.textContent = cnt;
    if (btnPull) btnPull.disabled = cnt === 0;
    if (chkAll) {
      const visibleSelected = lastFilteredCatalog.filter(it => selectedCatalog.has(it.name)).length;
      chkAll.checked = lastFilteredCatalog.length > 0 && visibleSelected === lastFilteredCatalog.length;
      chkAll.indeterminate = visibleSelected > 0 && visibleSelected < lastFilteredCatalog.length;
    }
  }

  async function pullSelectedCatalog() {
    const targets = [...selectedCatalog];
    if (!targets.length) return;
    selectedCatalog.clear();
    updateCatalogBatchUI();
    renderCatalog();

    let started = 0;
    for (const name of targets) {
      try {
        const res = await api("/api/pull", "POST", { name, mode: pullMode });
        pullJobs[res.job.model] = res.job;
        started++;
      } catch (e) {
        showToast(`${name}: ${e.message}`);
      }
    }
    if (started > 0) {
      showToast(`${started} (${pullMode.toUpperCase()})`);
      renderCatalog();
      ensurePullPolling();
    }
  }

  function openBatchExportModal() {
    const targets = [...selectedInstalled];
    if (!targets.length) return;
    openModal(`
      ${sheetHeader(`Exportar (${targets.length})`, IC.export, escapeHtml(targets.join(", ")))}
      <div class="field">
        <label>${IC.export} Pasta</label>
        <input id="inpBatchExportDir" type="text" value="${escapeAttr(normalizePathDisplay(defaultExportDir))}" oninput="this.value = normalizePathDisplay(this.value)" />
      </div>
      <div class="sheet-foot">
        <button class="btn btn-blue" onclick="submitBatchExport()">${IC.download} ${targets.length} ZIP</button>
      </div>
    `);
  }

  async function submitBatchExport() {
    const targets = [...selectedInstalled];
    const destDir = normalizePathDisplay(document.getElementById("inpBatchExportDir").value);
    if (!targets.length || !destDir) return;
    closeModal();
    showToast(`0 / ${targets.length}`);

    let okCount = 0;
    for (const name of targets) {
      try {
        await api("/api/export", "POST", { name, dest_dir: destDir });
        okCount++;
      } catch (e) {
        showToast(`${name}: ${e.message}`);
      }
    }
    showToast(`${okCount} / ${targets.length} ZIP`);
  }

  function openBatchDeleteModal() {
    const targets = [...selectedInstalled];
    if (!targets.length) return;
    openModal(`
      ${sheetHeader(`Excluir (${targets.length})`, IC.trash, escapeHtml(targets.join(", ")))}
      <div class="sheet-foot">
        <button class="btn btn-red" onclick="submitBatchDelete()">${IC.trash} ${targets.length}</button>
      </div>
    `);
  }

  async function submitBatchDelete() {
    const targets = [...selectedInstalled];
    if (!targets.length) return;
    closeModal();

    let okCount = 0;
    for (const name of targets) {
      try {
        await api("/api/delete", "POST", { name });
        selectedInstalled.delete(name);
        okCount++;
      } catch (e) {
        showToast(`${name}: ${e.message}`);
      }
    }
    showToast(`${okCount} / ${targets.length}`);
    await loadAll();
  }

  function ensurePullPolling() {
    const hasActive = Object.values(pullJobs).some(j => j.status === "downloading");
    if (hasActive && !pullPollTimer) {
      pullPollTimer = setInterval(pollPullStatus, 1200);
    } else if (!hasActive && pullPollTimer) {
      clearInterval(pullPollTimer);
      pullPollTimer = null;
    }
  }

  async function pollPullStatus() {
    try {
      const data = await api("/api/pull-status");
      const prevActive = Object.values(pullJobs).filter(j => j.status === "downloading").map(j => j.model);
      pullJobs = data.jobs || {};
      renderCatalog();

      const stillActive = Object.values(pullJobs).filter(j => j.status === "downloading").map(j => j.model);
      const finished = prevActive.filter(m => !stillActive.includes(m));
      if (finished.length > 0) {
        showToast(finished[0]);
        await loadAll();
      }
      ensurePullPolling();
    } catch (_) {}
  }

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, c => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }[c]));
  }

  function escapeAttr(str) {
    return String(str).replace(/\\/g, "\\\\").replace(/'/g, "\\'");
  }

  function sheetHeader(title, iconSvg, sub = "") {
    return `
      <div class="sheet-head">
        <div class="sheet-title">${iconSvg}<span>${title}</span></div>
        <button class="icon-btn" onclick="closeModal()" title="Fechar">${IC.close}</button>
      </div>
      ${sub ? `<div class="sheet-sub">${sub}</div>` : ""}
    `;
  }

  function openCopyModal(source) {
    openModal(`
      ${sheetHeader("Copiar", IC.copy, escapeHtml(source))}
      <div class="field">
        <label>${IC.edit} Novo nome</label>
        <input id="inpCopyName" type="text" value="${escapeAttr(`${source}-copy`)}" />
      </div>
      <div class="sheet-foot">
        <button class="btn btn-blue" onclick="submitCopy('${escapeAttr(source)}')">${IC.check} OK</button>
      </div>
    `);
  }

  async function submitCopy(source) {
    const dest = document.getElementById("inpCopyName").value.trim();
    if (!dest) return;
    closeModal();
    try {
      const res = await api("/api/copy", "POST", { source, destination: dest });
      showToast(res.name || dest);
      await loadAll();
    } catch (e) {
      showToast(e.message);
    }
  }

  function openRenameModal(oldName) {
    openModal(`
      ${sheetHeader("Renomear", IC.edit, escapeHtml(oldName))}
      <div class="field">
        <label>${IC.edit} Nome</label>
        <input id="inpRename" type="text" value="${escapeAttr(oldName)}" />
      </div>
      <div class="sheet-foot">
        <button class="btn btn-blue" onclick="submitRename('${escapeAttr(oldName)}')">${IC.check} OK</button>
      </div>
    `);
  }

  async function submitRename(oldName) {
    const newName = document.getElementById("inpRename").value.trim();
    if (!newName || newName === oldName) return;
    closeModal();
    try {
      const res = await api("/api/rename", "POST", { old_name: oldName, new_name: newName });
      showToast(res.new_name || newName);
      await loadAll();
    } catch (e) {
      showToast(e.message);
    }
  }

  function estimateMemoryGB(modelBytes, numCtx) {
    const weightsGB = (modelBytes || 2.0 * (1024 ** 3)) / (1024 ** 3);
    const kTokens = Math.max(0.5, numCtx / 1024);
    const kvCacheGB = (kTokens / 8) * (0.55 + weightsGB * 0.14);
    return { totalGB: weightsGB + kvCacheGB + 0.45 };
  }

  function buildContextOptions(selectedK = 4) {
    const kValues = [
      0, 1, 2, 4, 8, 12, 16, 24, 32, 48, 64, 96, 128,
      160, 192, 224, 256, 320, 384, 448, 500, 512,
      640, 768, 896, 1000
    ];
    return kValues.map(k => {
      const tokens = k === 0 ? 512 : k * 1024;
      const selected = k === selectedK ? " selected" : "";
      return `<option value="${tokens}" data-k="${k}"${selected}>${k}K</option>`;
    }).join("");
  }

  function openTuneModal(source, sizeBytes) {
    window._tuneSource = source;
    window._tuneBytes = sizeBytes;
    window._tuneMode = "gpu";
    const [rawRepo, rawTag] = source.includes(":") ? source.split(":") : [source, "latest"];
    window._tuneBaseClean = rawRepo.replace(/-(gpu|cpu|vram|ram)(-\d+k)?$/i, "");
    window._tuneTag = rawTag || "latest";

    openModal(`
      ${sheetHeader("Ajustes", IC.sliders, escapeHtml(source))}
      <div class="field">
        <label>${IC.zap} Dispositivo</label>
        <div class="seg">
          <button type="button" id="segGpu" class="active" onclick="setTuneMode('gpu')">${IC.gpu} GPU</button>
          <button type="button" id="segCpu" onclick="setTuneMode('cpu')">${IC.cpu} CPU</button>
        </div>
      </div>
      <div class="field">
        <label>${IC.sliders} Contexto (K)</label>
        <select id="selCtx" onchange="updateTuneUI()">
          ${buildContextOptions(4)}
        </select>
      </div>
      <div class="est-box" id="memEstimateBox"></div>
      <div class="field">
        <label>${IC.edit} Nome</label>
        <input id="inpTuneName" type="text" value="${escapeAttr(window._tuneBaseClean)}-gpu:${escapeAttr(window._tuneTag)}" />
      </div>
      <div class="sheet-foot">
        <button class="btn btn-blue" onclick="submitTune()">${IC.check} Criar</button>
      </div>
    `);
    updateTuneUI();
  }

  function setTuneMode(mode) {
    window._tuneMode = mode;
    document.getElementById("segGpu").classList.toggle("active", mode === "gpu");
    document.getElementById("segCpu").classList.toggle("active", mode === "cpu");
    updateTuneUI();
  }

  function updateTuneUI() {
    const mode = window._tuneMode || "gpu";
    const selEl = document.getElementById("selCtx");
    const ctx = parseInt(selEl.value, 10);
    const opt = selEl.options[selEl.selectedIndex];
    const kNum = opt && opt.dataset.k !== undefined ? parseInt(opt.dataset.k, 10) : Math.round(ctx / 1024);
    const kTag = kNum !== 4 ? `-${kNum}k` : "";
    document.getElementById("inpTuneName").value = `${window._tuneBaseClean}-${mode}${kTag}:${window._tuneTag}`;

    const est = estimateMemoryGB(window._tuneBytes, ctx);
    const userVram = hwSpecs.vram_total_gb || 0.1;
    const userRamFree = hwSpecs.ram_free_gb || 4.0;
    const pct = mode === "cpu" || !hwSpecs.has_gpu
      ? Math.min(100, Math.round((est.totalGB / Math.max(0.1, userRamFree)) * 100))
      : Math.min(100, Math.round((est.totalGB / userVram) * 100));

    let color = "var(--green)";
    let msg = `VRAM: ${est.totalGB.toFixed(2)}G / ${userVram.toFixed(1)}G`;
    if (mode === "cpu" || !hwSpecs.has_gpu) {
      if (est.totalGB > userRamFree) {
        color = "var(--red)";
        msg = `Excede RAM livre (${est.totalGB.toFixed(2)}G > ${userRamFree.toFixed(1)}G)`;
      } else if (est.totalGB > userRamFree * 0.85) {
        color = "var(--orange)";
        msg = `No limite da RAM livre: ${est.totalGB.toFixed(2)}G / ${userRamFree.toFixed(1)}G`;
      } else {
        color = "var(--green)";
        msg = `Cabe na RAM livre: ${est.totalGB.toFixed(2)}G / ${userRamFree.toFixed(1)}G`;
      }
    } else if (est.totalGB > userVram) {
      color = "var(--red)";
      msg = `Excede VRAM (${est.totalGB.toFixed(2)}G > ${userVram.toFixed(1)}G) → RAM/CPU`;
    } else if (est.totalGB > userVram * 0.88) {
      color = "var(--orange)";
      msg = `No limite da VRAM: ${est.totalGB.toFixed(2)}G / ${userVram.toFixed(1)}G`;
    }

    document.getElementById("memEstimateBox").innerHTML = `
      <div class="est-row"><span>${kNum}K</span><span>~${est.totalGB.toFixed(2)} GB</span></div>
      <div class="track"><div class="fill" style="width:${pct}%;background:${color};"></div></div>
      <div class="est-msg" style="color:${color};">${msg}</div>
    `;
  }

  async function submitTune() {
    const newName = document.getElementById("inpTuneName").value.trim();
    const numCtx = parseInt(document.getElementById("selCtx").value, 10);
    const numGpu = window._tuneMode === "gpu" ? 99 : 0;
    if (!newName) return;
    closeModal();
    try {
      const res = await api("/api/create-tuned", "POST", {
        from_model: window._tuneSource,
        name: newName,
        num_gpu: numGpu,
        num_ctx: numCtx
      });
      showToast(res.name || newName);
      await loadAll();
    } catch (e) {
      showToast(e.message);
    }
  }

  function openExportModal(name) {
    openModal(`
      ${sheetHeader("Exportar .ZIP", IC.export, escapeHtml(name))}
      <div class="field">
        <label>${IC.export} Pasta</label>
        <input id="inpExportDir" type="text" value="${escapeAttr(normalizePathDisplay(defaultExportDir))}" oninput="this.value = normalizePathDisplay(this.value)" />
      </div>
      <div class="sheet-foot">
        <button class="btn btn-blue" onclick="submitExport('${escapeAttr(name)}')">${IC.download} ZIP</button>
      </div>
    `);
  }

  async function submitExport(name) {
    const destDir = normalizePathDisplay(document.getElementById("inpExportDir").value);
    if (!destDir) return;
    closeModal();
    try {
      const res = await api("/api/export", "POST", { name, dest_dir: destDir });
      showToast(normalizePathDisplay(res.zip_path));
    } catch (e) {
      showToast(e.message);
    }
  }

  function openImportModal() {
    openModal(`
      ${sheetHeader("Importar", IC.download, ".zip · .gguf")}
      <div class="field">
        <label>${IC.download} Arquivo</label>
        <input id="inpImportPath" type="text" placeholder="C:\\caminho\\modelo.zip" oninput="this.value = normalizePathDisplay(this.value)" />
      </div>
      <div class="field">
        <label>${IC.edit} Nome</label>
        <input id="inpImportName" type="text" placeholder="auto" />
      </div>
      <div class="sheet-foot">
        <button class="btn btn-blue" onclick="submitImport()">${IC.check} OK</button>
      </div>
    `);
  }

  async function submitImport() {
    const filePath = normalizePathDisplay(document.getElementById("inpImportPath").value);
    const customName = document.getElementById("inpImportName").value.trim();
    if (!filePath) return;
    closeModal();
    try {
      const res = await api("/api/import", "POST", { file_path: filePath, custom_name: customName });
      showToast(res.name);
      await loadAll();
    } catch (e) {
      showToast(e.message);
    }
  }

  function openDeleteModal(name) {
    openModal(`
      ${sheetHeader("Excluir", IC.trash, escapeHtml(name))}
      <div class="sheet-foot">
        <button class="btn btn-red" onclick="submitDelete('${escapeAttr(name)}')">${IC.trash} Excluir</button>
      </div>
    `);
  }

  async function submitDelete(name) {
    closeModal();
    try {
      await api("/api/delete", "POST", { name });
      showToast(name);
      await loadAll();
    } catch (e) {
      showToast(e.message);
    }
  }

  function openConfigModal() {
    const currentDir = normalizePathDisplay(document.getElementById("modelsDirText").textContent || "");
    openModal(`
      ${sheetHeader("OLLAMA_MODELS", IC.sliders)}
      <div class="field">
        <label>Diretório</label>
        <input id="inpModelsDir" type="text" value="${escapeAttr(currentDir)}" oninput="this.value = normalizePathDisplay(this.value)" />
      </div>
      <div class="sheet-foot">
        <button class="btn btn-blue" onclick="submitSaveConfig(false)">${IC.check} Salvar</button>
        <button class="btn btn-green" onclick="submitSaveConfig(true)">${IC.check} + Restart</button>
      </div>
    `);
  }

  async function submitSaveConfig(andRestart) {
    const modelsDir = normalizePathDisplay(document.getElementById("inpModelsDir").value);
    if (!modelsDir) return;
    closeModal();
    try {
      const res = await api("/api/config", "POST", { models_dir: modelsDir });
      const cleanSaved = normalizePathDisplay(res.models_dir);
      document.getElementById("modelsDirText").textContent = cleanSaved;
      document.getElementById("modelsDirChip").title = cleanSaved;
      if (andRestart) {
        await restartOllama();
      } else {
        showToast(cleanSaved);
        await loadAll();
      }
    } catch (e) {
      showToast(e.message);
    }
  }

  async function restartOllama() {
    const dot = document.getElementById("statusDot");
    dot.classList.add("off");
    showToast("Restart...");
    try {
      const res = await api("/api/restart", "POST", {});
      showToast(res.message || "OK");
      setTimeout(loadAll, 1200);
    } catch (e) {
      showToast(e.message);
      await loadAll();
    }
  }

  window.addEventListener("DOMContentLoaded", loadAll);
</script>
</body>
</html>
"""


class ReusableThreadingServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        print(f"[HTTP] {self.address_string()} - {format % args}")

    def _send_json(self, code: int, payload: dict):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            raw = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if self.path == "/api/tags":
            code, data = ollama_request("GET", "/api/tags")
            self._send_json(code, data)
            return

        if self.path == "/api/ps":
            code, data = ollama_request("GET", "/api/ps")
            self._send_json(code, data)
            return

        if self.path == "/api/catalog":
            with PULL_LOCK:
                jobs_copy = dict(PULL_JOBS)
            self._send_json(200, {
                "catalog": MODEL_CATALOG,
                "jobs": jobs_copy,
            })
            return

        if self.path == "/api/pull-status":
            with PULL_LOCK:
                jobs_copy = dict(PULL_JOBS)
            self._send_json(200, {"jobs": jobs_copy})
            return

        if self.path == "/api/info":
            self._send_json(200, {
                "hardware": detect_hardware_specs(),
                "models_dir": format_clean_path(get_ollama_models_dir()),
                "default_export_dir": format_clean_path(Path.home() / "Desktop" / "OllamaExports"),
            })
            return

        self._send_json(404, {"error": "Rota não encontrada"})

    def do_POST(self):
        try:
            body = self._read_json()
        except Exception as e:
            self._send_json(400, {"error": f"JSON inválido: {e}"})
            return

        if self.path == "/api/pull":
            name = normalize_model_name(body.get("name", ""))
            mode = (body.get("mode", "auto") or "auto").strip().lower()
            if not name:
                self._send_json(400, {"error": "Informe o nome do modelo para baixar"})
                return
            job = start_pull_job(name, mode)
            self._send_json(200, {"ok": True, "job": job})
            return

        if self.path == "/api/copy":
            source = body.get("source", "").strip()
            dest = normalize_model_name(body.get("destination", ""))
            if not source or not dest:
                self._send_json(400, {"error": "Informe origem e destino"})
                return
            code, data = ollama_request("POST", "/api/copy", {"source": source, "destination": dest})
            if code < 400 and "error" not in data:
                data["name"] = dest
            self._send_json(code, data)
            return

        if self.path == "/api/rename":
            old_name = body.get("old_name", "").strip()
            new_name = normalize_model_name(body.get("new_name", ""))
            if not old_name or not new_name:
                self._send_json(400, {"error": "Informe nome antigo e novo"})
                return
            if normalize_model_name(old_name) == new_name:
                self._send_json(400, {"error": "O novo nome é igual ao atual"})
                return

            code, data = ollama_request("POST", "/api/copy", {"source": old_name, "destination": new_name})
            if code >= 400 or "error" in data:
                self._send_json(code if code >= 400 else 500, data)
                return

            installed = list_installed_names()
            if new_name not in installed:
                self._send_json(500, {
                    "error": f"Falha na verificação: '{new_name}' não apareceu na lista. Modelo original preservado."
                })
                return

            del_code, del_data = ollama_request("DELETE", "/api/delete", {"name": old_name})
            if del_code >= 400 or "error" in del_data:
                self._send_json(del_code if del_code >= 400 else 500, del_data)
                return
            self._send_json(200, {"ok": True, "new_name": new_name})
            return

        if self.path == "/api/create-tuned":
            from_model = body.get("from_model", "").strip()
            name = normalize_model_name(body.get("name", ""))
            num_gpu = int(body.get("num_gpu", 99))
            num_ctx = int(body.get("num_ctx", 4096))
            if not from_model or not name:
                self._send_json(400, {"error": "Informe modelo base e novo nome"})
                return
            payload = {
                "model": name,
                "from": from_model,
                "parameters": {
                    "num_gpu": num_gpu,
                    "num_ctx": num_ctx,
                },
                "stream": False,
            }
            code, data = ollama_request("POST", "/api/create", payload)
            if code < 400 and "error" not in data:
                data["name"] = name
            self._send_json(code, data)
            return

        if self.path == "/api/export":
            name = body.get("name", "").strip()
            dest_dir = normalize_backslashes(body.get("dest_dir", ""))
            if not name or not dest_dir:
                self._send_json(400, {"error": "Informe o modelo e a pasta de destino"})
                return
            try:
                zip_path = export_model_zip(name, dest_dir)
                self._send_json(200, {"ok": True, "zip_path": zip_path})
            except Exception as e:
                self._send_json(500, {"error": str(e)})
            return

        if self.path == "/api/import":
            file_path = normalize_backslashes(body.get("file_path", ""))
            custom_name = body.get("custom_name", "").strip()
            if not file_path:
                self._send_json(400, {"error": "Informe o caminho do arquivo"})
                return
            try:
                imported_name = import_model_from_path(file_path, custom_name)
                self._send_json(200, {"ok": True, "name": imported_name})
            except Exception as e:
                self._send_json(500, {"error": str(e)})
            return

        if self.path == "/api/delete":
            name = body.get("name", "").strip()
            if not name:
                self._send_json(400, {"error": "Informe o nome do modelo"})
                return
            code, data = ollama_request("DELETE", "/api/delete", {"name": name})
            self._send_json(code, data)
            return

        if self.path == "/api/config":
            models_dir = normalize_backslashes(body.get("models_dir", ""))
            try:
                saved_dir = set_models_directory(models_dir)
                self._send_json(200, {"ok": True, "models_dir": saved_dir})
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if self.path == "/api/restart":
            try:
                result = restart_ollama_service()
                self._send_json(200, result)
            except Exception as e:
                self._send_json(500, {"error": f"Falha ao reiniciar Ollama: {e}"})
            return

        self._send_json(404, {"error": "Rota não encontrada"})


def main():
    apply_persisted_models_dir()
    url = f"http://127.0.0.1:{PORT}"
    print(f"Servidor rodando em {url} (Ollama em {OLLAMA_HOST})")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    with ReusableThreadingServer(("127.0.0.1", PORT), Handler) as httpd:
        httpd.serve_forever()


if __name__ == "__main__":
    main()