"""
Fotos da ficha no Google Drive para o Gerador de Relatórios.

A pasta da ficha é a mesma usada pelo pipeline (`_upload_images_from_messages`):
primeiro pelo `drive_folder_url` do atendimento mais recente da ficha; se não houver,
pela pasta com o nome da ficha no Drive. Os arquivos têm nome
`AAAAMMDD_HHMMSS_FICHA_NNN.ext`, então ordenar por nome = ordem cronológica.

Segurança: a conta do Drive enxerga muito mais do que a pasta da ficha. Só entregamos
arquivos que constam na listagem da pasta daquela ficha (guardada no Redis por 1h).
"""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import redis as redis_lib
from sqlmodel import Session, select

from app.core.config import settings
from app.core.database import engine
from app.models.domain import SessionRecord
from app.services.gdrive import get_drive_service

_redis = redis_lib.from_url(settings.REDIS_URL, decode_responses=True)
_CACHE_TTL = 3600
_FOLDER_MIME = "application/vnd.google-apps.folder"
_MAX_FOTOS_LISTADAS = 300
_thread_local = threading.local()


class DriveIndisponivel(Exception):
    """Drive sem credenciais (modo mock)."""


def _cache_key(ficha: str) -> str:
    return f"gerador:drive:{ficha}"


def _service():
    """Um cliente do Drive por thread (o httplib2 do googleapiclient não é thread-safe)."""
    svc = getattr(_thread_local, "svc", None)
    if svc is None:
        svc = get_drive_service()
        if svc is None:
            raise DriveIndisponivel("Google Drive não configurado")
        _thread_local.svc = svc
    return svc


def _q(valor: str) -> str:
    return valor.replace("\\", "\\\\").replace("'", "\\'")


def _pasta_da_ficha(ficha: str) -> tuple[str | None, str | None]:
    """(folder_id, url) da pasta da ficha, ou (None, None)."""
    with Session(engine) as s:
        rec = s.exec(
            select(SessionRecord)
            .where(SessionRecord.ficha == ficha, SessionRecord.drive_folder_url != None)  # noqa: E711
            .order_by(SessionRecord.created_at.desc())
        ).first()
    if rec and rec.drive_folder_url and "/folders/" in rec.drive_folder_url:
        folder_id = rec.drive_folder_url.rstrip("/").split("/folders/")[-1].split("?")[0]
        if folder_id and not folder_id.startswith("mock-"):
            return folder_id, rec.drive_folder_url

    res = _service().files().list(
        q=f"mimeType='{_FOLDER_MIME}' and name='{_q(ficha)}' and trashed=false",
        fields="files(id)",
        orderBy="modifiedTime desc",
        pageSize=1,
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
        corpora="allDrives",
    ).execute()
    pastas = res.get("files", [])
    if not pastas:
        return None, None
    folder_id = pastas[0]["id"]
    return folder_id, f"https://drive.google.com/drive/folders/{folder_id}"


def listar_fotos(ficha: str) -> dict:
    """{"pasta": url | None, "fotos": [{"id", "nome", "mimeType"}]} em ordem cronológica."""
    folder_id, url = _pasta_da_ficha(ficha)
    fotos: list[dict] = []
    if folder_id:
        page_token = None
        while len(fotos) < _MAX_FOTOS_LISTADAS:
            res = _service().files().list(
                q=f"'{_q(folder_id)}' in parents and mimeType contains 'image/' and trashed=false",
                fields="nextPageToken, files(id, name, mimeType)",
                orderBy="name",
                pageSize=200,
                pageToken=page_token,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            ).execute()
            fotos += [{"id": f["id"], "nome": f["name"], "mimeType": f["mimeType"]} for f in res.get("files", [])]
            page_token = res.get("nextPageToken")
            if not page_token:
                break

    _redis.setex(_cache_key(ficha), _CACHE_TTL, json.dumps({f["id"]: f["mimeType"] for f in fotos}))
    return {"pasta": url, "fotos": fotos[:_MAX_FOTOS_LISTADAS]}


def mime_permitido(ficha: str, file_id: str) -> str | None:
    """mimeType do arquivo se ele pertence à pasta da ficha; senão None."""
    cache = _redis.get(_cache_key(ficha))
    if cache is None:
        listar_fotos(ficha)
        cache = _redis.get(_cache_key(ficha)) or "{}"
    return json.loads(cache).get(file_id)


def baixar_foto(file_id: str) -> bytes:
    return _service().files().get_media(fileId=file_id, supportsAllDrives=True).execute()


def baixar_fotos(file_ids: list[str]) -> dict[str, bytes]:
    """Baixa várias fotos em paralelo (ordem preservada pelo dict de retorno)."""
    if not file_ids:
        return {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        conteudos = list(ex.map(baixar_foto, file_ids))
    return dict(zip(file_ids, conteudos))
