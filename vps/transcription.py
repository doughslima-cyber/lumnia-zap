"""Transcricao de audios do WhatsApp com faster-whisper.

Modulo independente: nao conhece o MCP nem a bridge. Recebe o caminho de um
arquivo de audio (ogg/opus do WhatsApp, mp3, m4a, wav...) e devolve o texto.

Configuracao por variaveis de ambiente (todas opcionais):
    LUMNIAZAP_WHISPER_MODEL         modelo (tiny, base, small, medium, large-v3,
                                    turbo...). Padrao: small
    LUMNIAZAP_WHISPER_DEVICE        cpu ou cuda. Padrao: cpu
    LUMNIAZAP_WHISPER_COMPUTE_TYPE  int8, int8_float16, float16, float32.
                                    Padrao: int8
    LUMNIAZAP_WHISPER_THREADS       threads de CPU. Padrao: 0 (automatico)
    LUMNIAZAP_WHISPER_MODEL_DIR     pasta onde o modelo e baixado/guardado.
                                    Padrao: cache do HuggingFace (~/.cache/huggingface)
    LUMNIAZAP_WHISPER_BEAM_SIZE     beam size. Padrao: 5
    LUMNIAZAP_TRANSCRIPT_CACHE      1 para guardar a transcricao ao lado do
                                    audio (arquivo .transcricao.json) e nao
                                    transcrever de novo. Padrao: 1

O modelo e carregado uma unica vez (na primeira chamada) e reaproveitado.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, Optional

_MODEL = None
_MODEL_KEY: Optional[tuple] = None
_MODEL_LOCK = threading.Lock()
# faster-whisper ja usa varias threads por chamada; serializar evita que dois
# pedidos simultaneos disputem a CPU e estourem a memoria.
_TRANSCRIBE_LOCK = threading.Lock()


def _env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


def model_config() -> Dict[str, Any]:
    return {
        "model": _env("LUMNIAZAP_WHISPER_MODEL", "small"),
        "device": _env("LUMNIAZAP_WHISPER_DEVICE", "cpu"),
        "compute_type": _env("LUMNIAZAP_WHISPER_COMPUTE_TYPE", "int8"),
        "cpu_threads": int(_env("LUMNIAZAP_WHISPER_THREADS", "0")),
        "download_root": os.environ.get("LUMNIAZAP_WHISPER_MODEL_DIR") or None,
        "beam_size": int(_env("LUMNIAZAP_WHISPER_BEAM_SIZE", "5")),
        "cache": _env("LUMNIAZAP_TRANSCRIPT_CACHE", "1") not in ("0", "false", "no"),
    }


def get_model():
    """Carrega o WhisperModel uma vez e devolve sempre a mesma instancia."""
    global _MODEL, _MODEL_KEY
    cfg = model_config()
    key = (cfg["model"], cfg["device"], cfg["compute_type"], cfg["cpu_threads"], cfg["download_root"])
    if _MODEL is not None and _MODEL_KEY == key:
        return _MODEL
    with _MODEL_LOCK:
        if _MODEL is None or _MODEL_KEY != key:
            from faster_whisper import WhisperModel  # import tardio: o servidor sobe mesmo sem o pacote

            _MODEL = WhisperModel(
                cfg["model"],
                device=cfg["device"],
                compute_type=cfg["compute_type"],
                cpu_threads=cfg["cpu_threads"],
                download_root=cfg["download_root"],
            )
            _MODEL_KEY = key
    return _MODEL


def _cache_path(audio_path: str) -> str:
    return audio_path + ".transcricao.json"


def _read_cache(audio_path: str, model_name: str, language: Optional[str]) -> Optional[Dict[str, Any]]:
    path = _cache_path(audio_path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if data.get("model") != model_name:
        return None
    if language and data.get("requested_language") not in (language, None):
        return None
    return data


def _write_cache(audio_path: str, data: Dict[str, Any]) -> None:
    try:
        with open(_cache_path(audio_path), "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
    except OSError:
        pass  # pasta somente leitura: segue sem cache


def transcribe_file(
    audio_path: str,
    language: Optional[str] = "pt",
    include_segments: bool = False,
    use_cache: Optional[bool] = None,
) -> Dict[str, Any]:
    """Transcreve um arquivo de audio.

    Args:
        audio_path: caminho do arquivo no disco.
        language: codigo do idioma ("pt", "en"...). None ou "auto" detecta sozinho.
        include_segments: devolve tambem os trechos com inicio/fim em segundos.
        use_cache: sobrepoe LUMNIAZAP_TRANSCRIPT_CACHE.

    Returns:
        dict com text, language, language_probability, duration_s,
        processing_s, model e (opcional) segments.
    """
    if not audio_path or not os.path.isfile(audio_path):
        raise FileNotFoundError(f"Arquivo de audio nao encontrado: {audio_path}")

    cfg = model_config()
    lang = None if (language is None or str(language).lower() in ("", "auto")) else language
    cache_on = cfg["cache"] if use_cache is None else use_cache

    if cache_on:
        cached = _read_cache(audio_path, cfg["model"], lang)
        if cached and (cached.get("segments") is not None or not include_segments):
            result = dict(cached)
            if not include_segments:
                result.pop("segments", None)
            result["cached"] = True
            return result

    model = get_model()
    started = time.monotonic()
    with _TRANSCRIBE_LOCK:
        segments_iter, info = model.transcribe(
            audio_path,
            language=lang,
            beam_size=cfg["beam_size"],
            vad_filter=True,  # corta silencios longos, comuns em audio de WhatsApp
            condition_on_previous_text=False,  # reduz repeticoes em audios longos
        )
        segments = [
            {"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()}
            for s in segments_iter  # o gerador so transcreve quando consumido
        ]
    elapsed = time.monotonic() - started

    text = " ".join(s["text"] for s in segments if s["text"]).strip()
    result: Dict[str, Any] = {
        "text": text,
        "language": info.language,
        "language_probability": round(float(info.language_probability), 3),
        "duration_s": round(float(info.duration), 1),
        "processing_s": round(elapsed, 1),
        "model": cfg["model"],
        "requested_language": lang,
        "segments": segments,
    }
    if cache_on:
        _write_cache(audio_path, result)
    if not include_segments:
        result.pop("segments")
    result["cached"] = False
    return result
