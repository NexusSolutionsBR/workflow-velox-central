import re

import httpx
from app.core.config import settings


async def fetch_session_type(session_id: str):
    """
    Retorna o tipo da sessão na Helena ("INDIVIDUAL" ou "GROUP"),
    ou None se não for possível consultar.
    """
    url = settings.HELENA_API_URL.replace("/v1/message", f"/v2/session/{session_id}")
    headers = {"Authorization": f"Bearer {settings.HELENA_API_KEY}"}
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            return response.json().get("type")
    except Exception as e:
        print(f"Erro consultando o tipo da sessão: {e}")
        return None


async def fetch_session_notes(session_id: str) -> list[dict]:
    """
    Busca as notas internas da sessão na Helena (`/v1/session/{id}/note`).
    A listagem de mensagens não traz as notas. Em caso de erro, devolve as
    notas já obtidas (ou lista vazia) — as notas são opcionais.
    """
    url = settings.HELENA_API_URL.replace("/v1/message", f"/v1/session/{session_id}/note")
    headers = {"Authorization": f"Bearer {settings.HELENA_API_KEY}"}
    notes: list[dict] = []
    page = 1
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            while True:
                response = await client.get(
                    url, params={"PageNumber": page, "PageSize": 100}, headers=headers
                )
                response.raise_for_status()
                data = response.json()
                if isinstance(data, list):
                    notes.extend(data)
                    break
                if not isinstance(data, dict):
                    break
                notes.extend(data.get("items") or [])
                if not data.get("hasMorePages"):
                    break
                page += 1
    except Exception as e:
        print(f"Erro buscando notas internas da sessão: {e}")
    return [n for n in notes if isinstance(n, dict)]


_NOTE_PREFIX = re.compile(r"^\s*\*?\s*nota\s*:?\s*\*?\s*:?\s*", re.IGNORECASE)
_SOLICITANTE_NOTE = re.compile(
    r"^(SR\.?|SRA\.?|SENHOR|SENHORA|SOLICITANTE|OPERADOR|OPERADORA)\b", re.IGNORECASE
)


def solicitante_from_notes(notes: list[dict]) -> str:
    """
    Escolhe, entre as notas internas, a que identifica o operador solicitante
    (texto começando com SR/SRA/SOLICITANTE/OPERADOR). Usa a primeira em ordem
    cronológica. Devolve o texto da nota ou "" se nenhuma servir.
    """
    ordered = sorted(notes, key=lambda n: n.get("createdAt") or "")
    for note in ordered:
        text = _NOTE_PREFIX.sub("", (note.get("text") or "").strip()).strip()
        if text and _SOLICITANTE_NOTE.match(text):
            return " ".join(text.split())
    return ""


async def fetch_session_messages(session_id: str):
    """
    Busca as mensagens de uma sessão da Helena, desconsiderando as apagadas.
    """
    messages = await _fetch_all_messages(session_id)
    return [m for m in messages if m.get("status") != "DELETED"]


async def _fetch_all_messages(session_id: str):
    """
    Busca todas as mensagens de uma sessão da Helena, paginando via
    `Page` + `hasMorePages` (paginação por número de página, não cursor).
    """
    all_messages = []
    page = 1
    headers = {"Authorization": f"Bearer {settings.HELENA_API_KEY}"}

    async with httpx.AsyncClient(timeout=30) as client:
        while True:
            params = {
                "SessionId": session_id,
                "PageNumber": page,
                "PageSize": 100,
                "OrderBy": "createdAt",
                "OrderDirection": "ASCENDING"
            }
            try:
                response = await client.get(
                    settings.HELENA_API_URL, params=params, headers=headers
                )
                response.raise_for_status()
                data = response.json()
            except Exception as e:
                print(f"Erro buscando página {page}: {e}. Retornando {len(all_messages)} itens parciais.")
                return all_messages

            if isinstance(data, list):
                all_messages.extend(data)
                return all_messages

            if not isinstance(data, dict):
                return all_messages

            items = data.get("items", [])
            all_messages.extend(items)
            print(
                f"[Helena] Página {data.get('pageNumber', page)}/{data.get('totalPages', '?')} — "
                f"{len(items)} itens (acumulado: {len(all_messages)}/{data.get('totalItems', '?')})"
            )

            if not data.get("hasMorePages"):
                return all_messages
            page += 1

    return all_messages
