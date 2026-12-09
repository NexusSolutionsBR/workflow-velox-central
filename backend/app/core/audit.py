"""
Auditoria: registra só as AÇÕES do operador, com nome legível, ficha e sessão.

Lista fechada (`_ACOES`): o que não está nela não é gravado — polling da fila (/tracker,
/status), listagens, prévias de fotos e consultas de apoio geravam uma linha a cada 2-3s
por usuário e enterravam o que importa. Rota nova que mereça auditoria entra em `_ACOES`.

Ficha e sessão vêm do caminho (`/sessions/{id}/...` → ficha do SessionRecord), da query
(`?ficha=`) ou do próprio endpoint via `anotar(request, ...)` quando estão no corpo
(ex.: /start, Gerador) — o middleware não lê o corpo da requisição.
"""

import json
import logging
import re
from typing import Any, Callable, Optional, Union

import jwt
from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, or_
from sqlmodel import Session, col, select
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.config import settings
from app.core.database import engine
from app.models.domain import AuditLog, ScheduledSync, SessionRecord

_SID = r"(?P<sid>[^/]+)"
_SYNC = r"(?P<sync>[^/]+)"


def _rotulo_relatorio(request: Request) -> str:
    q = request.query_params
    if q.get("download") == "true":
        return "Baixou PDF público" if q.get("public_only") == "true" else "Baixou PDF"
    return "Visualizou relatório"


Rotulo = Union[str, Callable[[Request], str]]

# (método, caminho depois de /api, rótulo)
_ACOES: list[tuple[str, re.Pattern[str], Rotulo]] = [
    (m, re.compile(p), r) for m, p, r in [
        ("POST", r"/auth/login", "Login"),
        ("POST", r"/auth/logout", "Logout"),
        ("POST", r"/sessions/start", "Iniciou processamento"),
        ("POST", rf"/sessions/{_SID}/cancel", "Parou processamento"),
        ("POST", rf"/sessions/{_SID}/summarize", "Gerou relatório com IA"),
        ("PUT", rf"/sessions/{_SID}/summary", "Salvou rascunho do relatório"),
        ("DELETE", rf"/sessions/{_SID}/summary", "Apagou relatório"),
        ("POST", rf"/sessions/{_SID}/sync-images", "Enviou novas imagens ao Drive"),
        ("GET", rf"/sessions/{_SID}/export", "Exportou relatório (.txt)"),
        ("GET", rf"/sessions/{_SID}/report-html", _rotulo_relatorio),
        ("GET", r"/sessions/report-by-ficha", _rotulo_relatorio),
        ("GET", rf"/sessions/{_SID}/debug-messages", "Baixou debug JSON"),
        ("POST", rf"/sessions/scheduled-syncs/{_SYNC}/run-now", "Executou sincronização agendada"),
        ("DELETE", rf"/sessions/scheduled-syncs/{_SYNC}", "Cancelou sincronização agendada"),
        ("POST", r"/center/mgm", "Inseriu MGM no Center"),
        ("POST", r"/gerador/resumo", "Gerador: descrição com IA"),
        ("POST", r"/gerador/documento", "Gerador: baixou DOCX"),
    ]
]


def _casar(metodo: str, path: str) -> Optional[tuple[Rotulo, dict[str, str]]]:
    if not path.startswith("/api/"):
        return None
    resto = path[len("/api"):]
    for m_acao, padrao, rotulo in _ACOES:
        if metodo == m_acao and (m := padrao.fullmatch(resto)):
            return rotulo, m.groupdict()
    return None


def _acao(request: Request) -> Optional[tuple[str, dict[str, str]]]:
    """(rótulo, grupos do caminho) se a requisição é uma ação auditada; senão None."""
    casou = _casar(request.method, request.url.path)
    if casou is None:
        return None
    rotulo, grupos = casou
    return (rotulo(request) if callable(rotulo) else rotulo), grupos


_FORMATO_ANTIGO = re.compile(r"(GET|POST|PUT|PATCH|DELETE|OPTIONS|HEAD) (/\S*)")
_LOTE = 1000


def limpar_registros_antigos() -> None:
    """Migra a auditoria gravada no formato antigo ("GET /api/sessions/tracker", uma linha
    por requisição): apaga o que não é ação do operador (polling, listagens, prévias) e
    dá rótulo legível + ficha às ações. Roda no startup; depois da 1ª vez não encontra nada.
    """
    with Session(engine) as db:
        antigos = db.exec(
            select(AuditLog.id, AuditLog.action, AuditLog.session_id, AuditLog.ficha).where(
                or_(*(col(AuditLog.action).like(f"{m} /%") for m in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD")))
            )
        ).all()
        if not antigos:
            return

        apagar: list[str] = []
        manter: list[tuple[str, str, Optional[str], Optional[str]]] = []  # id, rótulo, sessão, ficha
        for id_, action, session_id, ficha in antigos:
            m = _FORMATO_ANTIGO.fullmatch(action or "")
            casou = _casar(m.group(1), m.group(2)) if m else None
            if casou is None:
                apagar.append(id_)
                continue
            rotulo, grupos = casou
            # O formato antigo não guardava a query: PDF ou visualização não dá para distinguir
            texto = "Abriu relatório (PDF ou visualização)" if callable(rotulo) else rotulo
            manter.append((id_, texto, session_id or grupos.get("sid"), ficha))

        sids = {sid for _, _, sid, ficha in manter if sid and not ficha}
        fichas = dict(db.exec(
            select(SessionRecord.session_id, SessionRecord.ficha).where(col(SessionRecord.session_id).in_(sids))
        ).all()) if sids else {}
        for id_, texto, sid, ficha in manter:
            log = db.get(AuditLog, id_)
            if log:
                log.action = texto
                log.session_id = sid
                log.ficha = ficha or fichas.get(sid)
                db.add(log)
        for i in range(0, len(apagar), _LOTE):
            db.exec(delete(AuditLog).where(col(AuditLog.id).in_(apagar[i:i + _LOTE])))
        db.commit()
    logging.getLogger("uvicorn.error").info(
        "Auditoria: %d registro(s) de polling/consulta apagados e %d ação(ões) renomeadas do formato antigo",
        len(apagar), len(manter),
    )


def anotar(request: Request, **campos: Any) -> None:
    """Completa o registro de auditoria a partir do endpoint.

    Campos: `ficha`, `session_id`, `user_id` (login) e qualquer outro, que vai para os
    detalhes (payload) — ex.: modelo, quantidade de fotos, e-mail de um login recusado.
    """
    atual = getattr(request.state, "auditoria", None) or {}
    atual.update({k: v for k, v in campos.items() if v not in (None, "")})
    request.state.auditoria = atual


def _ip(request: Request) -> Optional[str]:
    # Atrás do Nginx o IP do cliente vem em X-Real-IP (o Nginx sobrescreve o cabeçalho);
    # sem proxy, é o IP da conexão.
    return request.headers.get("x-real-ip") or (request.client.host if request.client else None)


def _user_id_do_token(request: Request) -> Optional[str]:
    token = request.cookies.get("access_token")
    if not token:
        auth = request.headers.get("Authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else None
    if not token:
        return None
    try:
        return jwt.decode(token, settings.JWT_SECRET, algorithms=["HS256"]).get("id")
    except Exception:
        return None


def _gravar(registro: dict[str, Any], grupos: dict[str, str]) -> None:
    with Session(engine) as db:
        # Ficha/sessão a partir do caminho quando o endpoint não informou
        if grupos.get("sync") and not registro.get("ficha"):
            sync = db.get(ScheduledSync, grupos["sync"])
            if sync:
                registro["ficha"] = sync.ficha
                registro.setdefault("session_id", sync.session_id)
        sid = registro.get("session_id") or grupos.get("sid")
        if sid:
            registro["session_id"] = sid
            if not registro.get("ficha"):
                rec = db.exec(select(SessionRecord.ficha).where(SessionRecord.session_id == sid)).first()
                registro["ficha"] = rec
        db.add(AuditLog(**registro))
        db.commit()


class AuditLogMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        acao = _acao(request)
        if acao is None:
            return await call_next(request)
        rotulo, grupos = acao

        erro: Optional[str] = None
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        except Exception as exc:
            erro = str(exc)
            raise
        finally:
            extra = dict(getattr(request.state, "auditoria", None) or {})
            registro: dict[str, Any] = {
                "user_id": extra.pop("user_id", None) or _user_id_do_token(request),
                "ficha": extra.pop("ficha", None) or request.query_params.get("ficha"),
                "session_id": extra.pop("session_id", None),
                "action": rotulo,
                "endpoint": f"{request.method} {request.url.path}",
                "status": "SUCCESS" if status_code < 400 else "ERROR",
                "error": erro or (f"HTTP {status_code}" if status_code >= 400 else None),
                "ip": _ip(request),
                "payload": json.dumps(extra, ensure_ascii=False) if extra else None,
            }
            try:
                await run_in_threadpool(_gravar, registro, grupos)
            except Exception:
                pass  # falha na auditoria nunca derruba a requisição
