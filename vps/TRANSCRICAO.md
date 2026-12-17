# Transcrição de áudios no Lumniazap

Duas tools novas no servidor MCP do Lumniazap. O áudio é baixado e transcrito na própria VM com o faster-whisper, e só o texto volta para o Claude.

- **transcribe_audio(message_id, chat_jid, language="pt", include_timestamps=False):** transcreve um áudio.
- **transcribe_chat_audios(chat_jid, after, before, message_ids, limit=10, language="pt", include_from_me=True):** transcreve os áudios de uma conversa em ordem, com filtro de data ou de IDs. Se o lote passar de 4 minutos, o resto volta em `pending` para uma segunda chamada.

Cada transcrição fica guardada ao lado do áudio (`audio_xxx.ogg.transcricao.json`), então pedir o mesmo áudio de novo é instantâneo.

## Arquivos

- `transcription.py`: carrega o modelo uma vez e transcreve um arquivo.
- `transcription_tools.py`: registra as duas tools no FastMCP, usando o mesmo `whatsapp.download_media` do download_media.
- `requirements-transcricao.txt`: dependências, com as travas de versão necessárias.

## Instalação na VM

1. Copie `transcription.py` e `transcription_tools.py` para a pasta do servidor Python, a mesma do `main.py` e do `whatsapp.py`.

2. No `main.py`, logo depois de `mcp = FastMCP(...)`, acrescente:

   ```python
   from transcription_tools import register_transcription_tools
   register_transcription_tools(mcp)
   ```

   Se o `download_media` do Lumniazap não estiver em `whatsapp.download_media`, passe a função certa: `register_transcription_tools(mcp, download_fn=minha_funcao)`. Ela pode devolver o caminho (texto) ou um dict com `file_path`.

3. Instale as dependências no mesmo ambiente do servidor.

   Com uv (como no projeto original):

   ```bash
   uv add "faster-whisper>=1.1,<1.3" "av>=11,<17" "mcp[cli]>=1.6,<2"
   ```

   Com pip:

   ```bash
   pip install -r requirements-transcricao.txt
   ```

   Não precisa de ffmpeg no sistema: o faster-whisper decodifica o .ogg do WhatsApp sozinho.

4. Se roda em Docker, ponha as dependências no Dockerfile e monte um volume para o modelo não ser baixado a cada rebuild:

   ```dockerfile
   COPY requirements-transcricao.txt .
   RUN pip install --no-cache-dir -r requirements-transcricao.txt
   ENV LUMNIAZAP_WHISPER_MODEL_DIR=/models
   # opcional: baixa o modelo no build, para o primeiro áudio não esperar o download
   RUN python -c "from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8', download_root='/models')"
   ```

   No `docker run` ou no compose, monte `-v whisper-models:/models`.

5. Reinicie o servidor e teste com um áudio:

   ```bash
   python -c "from transcription import transcribe_file; print(transcribe_file('/caminho/audio.ogg'))"
   ```

   A primeira transcrição baixa o modelo (uns 480 MB no `small`) do Hugging Face, então a VM precisa de internet nessa hora.

## Ajustes por variável de ambiente

| Variável | Padrão | Para que serve |
|---|---|---|
| LUMNIAZAP_WHISPER_MODEL | small | `base` se faltar memória, `medium` ou `turbo` se quiser mais precisão |
| LUMNIAZAP_WHISPER_DEVICE | cpu | `cuda` se a VM tiver GPU |
| LUMNIAZAP_WHISPER_COMPUTE_TYPE | int8 | `float16` em GPU |
| LUMNIAZAP_WHISPER_THREADS | 0 (auto) | limitar CPU usada |
| LUMNIAZAP_WHISPER_MODEL_DIR | cache do HF | onde o modelo fica salvo |
| LUMNIAZAP_TRANSCRIPT_CACHE | 1 | 0 desliga o cache de transcrições |
| LUMNIAZAP_TRANSCRIBE_BUDGET_S | 240 | tempo máximo de um lote antes de devolver o resto em `pending` |

O `small` em int8 usa por volta de 1 GB de RAM. Numa VM de 2 vCPU, um áudio de 1 minuto leva algo entre 10 e 30 segundos; isso é uma estimativa, porque não deu para medir aqui.
