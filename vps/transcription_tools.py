"""Tools MCP de transcricao para o Lumniazap.

Integracao no main.py (depois de criar o `mcp = FastMCP(...)`):

    from transcription_tools import register_transcription_tools
    register_transcription_tools(mcp)

Registra duas tools:
    transcribe_audio(message_id, chat_jid, language="pt", include_timestamps=False)
    transcribe_chat_audios(chat_jid, after=None, before=None, message_ids=None,
                           limit=10, language="pt", include_from_me=True)

As duas baixam o audio pela mesma funcao do download_media (whatsapp.download_media)
e rodam o faster-whisper na propria VM. So o texto volta para o cliente.
"""

from __future__ import annotations

import os
import sqlite3
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

import anyio  # ja vem com o pacote mcp

from transcription import model_config, transcribe_file

# Limite de tempo de um lote, para a chamada MCP nao estourar o timeout do
# cliente. O que sobrar volta em "pendentes" para uma segunda chamada.
BATCH_TIME_BUDGET_S = float(os.environ.get("LUMNIAZAP_TRANSCRIBE_BUDGET_S", "240"))
MAX_BATCH = 50


def _resolve_path(download_result: Any) -> Optional[str]:
    """Aceita o retorno do download_media em qualquer formato que ele use.

    No projeto original ele devolve o caminho (str) ou None; no Lumniazap pode
    devolver um dict com file_path / user_copy_path.
    """
    if not download_result:
        return None
    if isinstance(download_result, str):
        return download_result
    if isinstance(download_result, dict):
        if download_result.get("success") is False:
            return None
        for key in ("file_path", "path", "user_copy_path"):
            value = download_result.get(key)
            if value and os.path.isfile(value):
                return value
        return download_result.get("file_path") or download_result.get("path")
    if isinstance(download_result, (list, tuple)) and download_result:
        return _resolve_path(download_result[0])
    return None


def register_transcription_tools(
    mcp,
    download_fn: Optional[Callable[[str, str], Any]] = None,
    messages_db_path: Optional[str] = None,
) -> None:
    """Registra as tools no servidor FastMCP.

    Args:
        mcp: instancia FastMCP do Lumniazap.
        download_fn: funcao (message_id, chat_jid) -> caminho/dict. Padrao:
            whatsapp.download_media, a mesma que o download_media usa.
        messages_db_path: caminho do messages.db da bridge. Padrao:
            whatsapp.MESSAGES_DB_PATH.
    """
    if download_fn is None or messages_db_path is None:
        import whatsapp  # modulo do proprio servidor

        download_fn = download_fn or whatsapp.download_media
        messages_db_path = messages_db_path or whatsapp.MESSAGES_DB_PATH

    def _download_and_transcribe(message_id: str, chat_jid: str, language: str, include_segments: bool) -> Dict[str, Any]:
        path = _resolve_path(download_fn(message_id, chat_jid))
        if not path or not os.path.isfile(path):
            return {"success": False, "message_id": message_id, "error": "Nao consegui baixar o audio dessa mensagem."}
        try:
            result = transcribe_file(path, language=language, include_segments=include_segments)
        except Exception as exc:  # noqa: BLE001 - devolve o erro ao cliente em vez de derrubar a tool
            return {"success": False, "message_id": message_id, "error": f"Falha na transcricao: {exc}"}
        result.pop("requested_language", None)
        return {"success": True, "message_id": message_id, **result}

    def _audio_messages(
        chat_jid: str,
        after: Optional[str],
        before: Optional[str],
        message_ids: Optional[List[str]],
        include_from_me: bool,
        limit: int,
    ) -> List[Dict[str, Any]]:
        sql = [
            "SELECT id, chat_jid, timestamp, sender, is_from_me, media_type FROM messages",
            "WHERE chat_jid = ? AND media_type = 'audio'",
        ]
        params: List[Any] = [chat_jid]
        if message_ids:
            sql.append(f"AND id IN ({','.join('?' for _ in message_ids)})")
            params.extend(message_ids)
        # mesmo criterio do list_messages: data ISO-8601 convertida em datetime
        if after:
            sql.append("AND timestamp > ?")
            params.append(datetime.fromisoformat(after))
        if before:
            sql.append("AND timestamp < ?")
            params.append(datetime.fromisoformat(before))
        if not include_from_me:
            sql.append("AND is_from_me = 0")
        sql.append("ORDER BY timestamp ASC LIMIT ?")
        params.append(limit)
        conn = sqlite3.connect(f"file:{messages_db_path}?mode=ro", uri=True)
        try:
            rows = conn.execute(" ".join(sql), params).fetchall()
        finally:
            conn.close()
        return [
            {"message_id": r[0], "chat_jid": r[1], "timestamp": str(r[2]), "sender": r[3], "is_from_me": bool(r[4])}
            for r in rows
        ]

    @mcp.tool()
    async def transcribe_audio(
        message_id: str,
        chat_jid: str,
        language: str = "pt",
        include_timestamps: bool = False,
    ) -> Dict[str, Any]:
        """Transcribe a WhatsApp voice note or audio message to text, on this server.

        Downloads the audio (same as download_media) and runs faster-whisper
        locally. Only the text comes back; no audio file is returned.

        Args:
            message_id: ID of the message with the audio (list_messages shows it as [audio - Message ID: ...])
            chat_jid: JID of the chat that holds the message
            language: language code, e.g. "pt" or "en"; "auto" to detect
            include_timestamps: also return segments with start/end seconds

        Returns:
            success, text, language, duration_s, processing_s, model, cached
            and, if asked, segments. On failure: success=False and error.
        """
        return await anyio.to_thread.run_sync(
            _download_and_transcribe, message_id, chat_jid, language, include_timestamps
        )

    @mcp.tool()
    async def transcribe_chat_audios(
        chat_jid: str,
        after: Optional[str] = None,
        before: Optional[str] = None,
        message_ids: Optional[List[str]] = None,
        limit: int = 10,
        language: str = "pt",
        include_from_me: bool = True,
    ) -> Dict[str, Any]:
        """Transcribe several audio messages of one chat, oldest first.

        Picks the chat's audio messages (optionally only the given message_ids
        and/or a time window), transcribes each on this server and returns the
        texts in order. Audios already transcribed come from cache. If the time
        budget runs out, the rest is listed in "pending": call again with
        after = the last returned timestamp.

        Args:
            chat_jid: JID of the chat
            after: only audios after this ISO-8601 date/time
            before: only audios before this ISO-8601 date/time
            message_ids: only these message IDs (optional)
            limit: max audios in this call (default 10, max 50)
            language: language code, "auto" to detect
            include_from_me: include audios sent by the account owner

        Returns:
            model, count, transcriptions (timestamp, sender, is_from_me,
            message_id, text, duration_s or error) and pending.
        """
        limit = max(1, min(int(limit), MAX_BATCH))

        def run() -> Dict[str, Any]:
            items = _audio_messages(chat_jid, after, before, message_ids, include_from_me, limit)
            started = time.monotonic()
            done: List[Dict[str, Any]] = []
            pending: List[str] = []
            for item in items:
                if done and time.monotonic() - started > BATCH_TIME_BUDGET_S:
                    pending.append(item["message_id"])
                    continue
                res = _download_and_transcribe(item["message_id"], chat_jid, language, False)
                entry = {**item}
                if res.get("success"):
                    entry.update(text=res["text"], duration_s=res["duration_s"], cached=res["cached"])
                else:
                    entry["error"] = res.get("error")
                done.append(entry)
            return {
                "success": True,
                "model": model_config()["model"],
                "count": len(done),
                "transcriptions": done,
                "pending": pending,
                "note": "Nenhum audio encontrado nesse filtro." if not items else None,
            }

        return await anyio.to_thread.run_sync(run)
