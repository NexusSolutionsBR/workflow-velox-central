import os
from urllib.parse import urlparse, parse_qs
from datetime import datetime
from zoneinfo import ZoneInfo
from html import escape
import re
import unicodedata
from fastapi import APIRouter, HTTPException, Depends, Query, Request
from fastapi.responses import PlainTextResponse, JSONResponse, HTMLResponse, Response
from fastapi.concurrency import run_in_threadpool
from pathlib import Path
from urllib.parse import quote
from pydantic import BaseModel
from typing import Any, Optional
from sqlmodel import select, Session, col, and_, or_
import redis as redis_lib
from app.core.config import settings
from app.core.database import get_session
from app.core.audit import anotar
from app.core.security import DbSessionDep, CurrentUserDep, AdminUserDep
from app.models.domain import SessionRecord, Summary, ScheduledSync, User
from app.services.tasks import process_session, summarize_session, sync_session_images
from app.services.velox import fetch_session_messages
from app.services.center_service import get_existing_occurrences, fetch_ficha_data as _fetch_center_data, IBGE_UF as _IBGE_UF

router = APIRouter()

_redis = redis_lib.from_url(settings.REDIS_URL, decode_responses=True)


def _sanitize_filename(name: str) -> str:
    return re.sub(r'[^\w\-]', '_', name)


def _fill_template(template: str, data: dict) -> str:
    """Substitui {{campo}} pelos valores do dict, escapando HTML. Placeholders sem correspondência viram '—'."""
    for key, value in data.items():
        # Campos vazios do Center aparecem como "—" no relatório
        safe = escape(str(value)) if value is not None and str(value).strip() else '—'
        template = template.replace('{{' + key + '}}', safe)
    return re.sub(r'\{\{[^}]+\}\}', '—', template)


def _fmt_date(value: str) -> str:
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(str(value).split(".")[0])
        return dt.strftime("%d/%m/%Y %H:%M")
    except Exception:
        return str(value)

def _fmt_currency(value) -> str:
    if value is None:
        return "—"
    try:
        v = float(value)
        return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except Exception:
        return str(value)

def _short_name(full_name) -> str:
    """Nome + último sobrenome (ex: "ELLEN JAMILLY MONTEIRO SANTOS" → "ELLEN SANTOS")."""
    parts = str(full_name or "").split()
    if len(parts) <= 2:
        return " ".join(parts)
    return f"{parts[0]} {parts[-1]}"


def _format_center_data(data: dict) -> dict:
    """Formata campos do Center para exibição: datas, moedas, booleanos, UF e nomes curtos."""
    if not data:
        return data
    d = dict(data)

    # Operador e supervisor no relatório: só nome + um sobrenome
    for f in ("usuario_lancamento", "supervisor"):
        if d.get(f):
            d[f] = _short_name(d[f])

    for f in ("data_criacao","data_lancamento","data_ocorrencia","data_acionamento",
              "data_autorizacao","data_chegada","data_previsao_chegada","data_encerramento",
              "data_encerramento_cobranca","data_finalizacao","data_confirmacao_prestador"):
        if f in d:
            d[f] = _fmt_date(d[f])

    for f in ("valor_veiculo","valor_carga","valor_total_recuperacao"):
        if f in d:
            d[f] = _fmt_currency(d[f])

    for f in ("previsao_cumprida","possui_ficha_filha"):
        if f in d:
            d[f] = "Sim" if d[f] else "Não"

    codigo_uf = d.get("estado_ocorrencia")
    if isinstance(codigo_uf, int):
        d["estado_uf"] = _IBGE_UF.get(codigo_uf, str(codigo_uf))
    else:
        d["estado_uf"] = str(codigo_uf) if codigo_uf else "—"

    return d


def _section_header(num: str, title_html: str) -> str:
    """Cabeçalho de seção numerada do relatório (selo amarelo + título). title_html já deve vir escapado."""
    return (
        f'<div class="section"><span class="section-num">{num}</span>'
        f'<h2 class="section-title">{title_html}</h2></div>'
    )


# Resumo em 4 blocos (summarizer_agent): os rótulos separam os parágrafos no PDF
_SUMMARY_BLOCK_LABEL = re.compile(r'\b(ACIONAMENTO|ATUAÇÃO NO LOCAL|RESULTADO|ENCERRAMENTO):\s*')


def _summary_line_html(line: str) -> str:
    """Uma linha do resumo em HTML. Se vier no modelo em blocos, cada bloco vira um
    parágrafo com o rótulo em negrito; senão, um parágrafo simples."""
    parts = _SUMMARY_BLOCK_LABEL.split(line)
    # split com grupo: [antes, rótulo1, texto1, rótulo2, texto2, ...]
    if len(parts) < 3:
        return f'<p class="summary-line">{escape(line)}</p>'
    html_parts = []
    if parts[0].strip():
        html_parts.append(f'<p class="summary-line">{escape(parts[0].strip())}</p>')
    for label, text in zip(parts[1::2], parts[2::2]):
        html_parts.append(
            f'<p class="summary-line summary-block"><strong>{escape(label)}:</strong> {escape(text.strip())}</p>'
        )
    return "".join(html_parts)


def _drive_folder_block(url: str) -> str:
    safe = escape(url)
    return (
        '<div class="drive-row data-row">'
        '<span class="label">Registros fotogr&aacute;ficos (Drive)</span>'
        f'<a href="{safe}" target="_blank" rel="noopener noreferrer">{safe}</a>'
        '</div>'
    )


def _center_notice_block(error: str) -> str:
    return f'<div class="center-notice">&#9888; Dados do Center n&atilde;o carregados &mdash; {escape(error)}</div>'


def _emissao_fields() -> dict:
    now = datetime.now(ZoneInfo("America/Cuiaba"))
    return {
        "data_emissao": now.strftime("%d/%m/%Y %H:%M"),
        "data_emissao_extenso": now.strftime("%d/%m/%Y às %H:%M"),
    }


_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def _render_report_pdf(html_content: str) -> bytes:
    """Converte o HTML do relatório em PDF no servidor (WeasyPrint).

    Gerar no servidor garante o nome do arquivo (Content-Disposition) — o diálogo
    de impressão do Windows ("Microsoft Print to PDF") ignora o <title> da página."""
    from weasyprint import HTML  # import lazy: só carrega pango quando gera PDF

    # Fonte Lato vem do pacote fonts-lato da imagem; evita depender do Google Fonts
    html_content = re.sub(r'<link[^>]+fonts\.(?:googleapis|gstatic)\.com[^>]*>', '', html_content)
    html_content = html_content.replace('src="/static/', f'src="{_STATIC_DIR.as_uri()}/')
    return HTML(string=html_content, base_url=_STATIC_DIR.as_uri() + "/").write_pdf()


def _pdf_attachment(pdf: bytes, filename: str) -> Response:
    # filename* (UTF-8) tem prioridade nos navegadores; filename= é o fallback sem acento
    ascii_name = unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode() or "relatorio.pdf"
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
    return Response(content=pdf, media_type="application/pdf", headers={"Content-Disposition": disposition})


_TEMPLATE_PATH = os.path.join(os.path.dirname(__file__), "..", "templates", "report.html")
_REPORT_TEMPLATE = open(_TEMPLATE_PATH, encoding="utf-8").read()



class StartSessionRequest(BaseModel):
    url: str
    ficha: str
    do_transcribe: bool = True
    do_upload_images: bool = True
    do_summary: bool = False
    do_insert_center: bool = False


class StartSessionResponse(BaseModel):
    message: str
    sessionId: str


@router.get("")
def list_sessions(
    current_user: CurrentUserDep,
    session: DbSessionDep,
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    ficha: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
):
    query = select(SessionRecord)
    if ficha:
        query = query.where(col(SessionRecord.ficha).contains(ficha))
    if status:
        query = query.where(SessionRecord.status == status)
    query = query.order_by(col(SessionRecord.created_at).desc())

    total = len(session.exec(query).all())
    records = session.exec(query.offset((page - 1) * per_page).limit(per_page)).all()

    user_ids = {r.user_id for r in records if r.user_id}
    users = {u.id: u.name for u in session.exec(select(User).where(col(User.id).in_(user_ids))).all()} if user_ids else {}

    summary_ids = {r.session_id for r in records}
    summaries = {
        s.session_id
        for s in session.exec(
            select(Summary).where(col(Summary.session_id).in_(summary_ids))
        ).all()
    }

    return {
        "total": total,
        "page": page,
        "perPage": per_page,
        "pages": max(1, (total + per_page - 1) // per_page),
        "items": [
            {
                "sessionId": r.session_id,
                "ficha": r.ficha or "",
                "status": r.status,
                "contactName": r.contact_name,
                "operatorName": users.get(r.user_id) if r.user_id else None,
                "hasSummary": r.session_id in summaries,
                "hasRawContent": bool(r.raw_content),
                "createdAt": r.created_at.isoformat() + "Z" if r.created_at.tzinfo is None else r.created_at.isoformat(),
            }
            for r in records
        ],
    }


_ACTIVE_STATUSES = ("PENDING", "PROCESSING", "SUMMARIZING", "SYNCING", "INSERTING")


@router.get("/tracker")
def track_sessions(
    current_user: CurrentUserDep,
    session: DbSessionDep,
    ids: Optional[str] = Query(default=None, description="sessionIds separados por vírgula"),
):
    """Status resumido de vários processamentos de uma vez (fila do Dashboard).

    Retorna as sessões pedidas em `ids` + todas as sessões ativas do usuário atual
    (para que processamentos iniciados em outra aba/computador também apareçam)."""
    requested = [i.strip() for i in (ids or "").split(",") if i.strip()][:50]

    cond = and_(SessionRecord.user_id == current_user.id, col(SessionRecord.status).in_(_ACTIVE_STATUSES))
    if requested:
        cond = or_(cond, col(SessionRecord.session_id).in_(requested))
    records = session.exec(
        select(SessionRecord).where(cond).order_by(col(SessionRecord.created_at).desc())
    ).all()

    sids = [r.session_id for r in records]
    summaries = {
        s.session_id
        for s in session.exec(select(Summary).where(col(Summary.session_id).in_(sids))).all()
    } if sids else set()

    last_logs: list = [None] * len(sids)
    log_counts: list = [0] * len(sids)
    if sids:
        try:
            pipe = _redis.pipeline()
            for sid in sids:
                pipe.lindex(f"pipeline_logs:{sid}", -1)
                pipe.llen(f"pipeline_logs:{sid}")
            res = pipe.execute()
            last_logs = res[0::2]
            log_counts = res[1::2]
        except Exception:
            pass

    return {
        "items": [
            {
                "sessionId": r.session_id,
                "ficha": r.ficha or "",
                "status": r.status,
                "contactName": r.contact_name,
                "errorMessage": r.error_message,
                "hasSummary": r.session_id in summaries,
                "lastLog": last_logs[i],
                "logCount": log_counts[i] or 0,
                "mine": r.user_id == current_user.id,
                "createdAt": r.created_at.isoformat() + "Z" if r.created_at.tzinfo is None else r.created_at.isoformat(),
            }
            for i, r in enumerate(records)
        ],
    }


@router.post("/start", response_model=StartSessionResponse)
def start_processing(data: StartSessionRequest, request: Request, current_user: CurrentUserDep, session: DbSessionDep):
    anotar(request, ficha=data.ficha)
    if not data.url or not data.ficha:
        raise HTTPException(status_code=400, detail="URL e Ficha são obrigatórios")

    session_id = ""
    try:
        parsed_url = urlparse(data.url)
        query_params = parse_qs(parsed_url.query)
        if "sessionId" in query_params:
            session_id = query_params["sessionId"][0]
        else:
            parts = parsed_url.path.strip("/").split("/")
            if parts:
                session_id = parts[-1]
    except Exception:
        raise HTTPException(status_code=400, detail="URL inválida")

    if not session_id or len(session_id) < 5:
        raise HTTPException(status_code=400, detail="Não foi possível extrair o sessionId da URL")
    anotar(request, session_id=session_id)

    # Impede processar a mesma ficha em duplicidade. Reprocessar a MESMA sessão é
    # permitido (o pipeline cancela o sync antigo); o bloqueio é só para outra sessão.
    _active = ("PENDING", "PROCESSING", "SUMMARIZING", "SYNCING", "INSERTING")
    dup_active = session.exec(
        select(SessionRecord)
        .where(SessionRecord.ficha == data.ficha)
        .where(SessionRecord.session_id != session_id)
        .where(col(SessionRecord.status).in_(_active))
    ).first()
    if dup_active:
        raise HTTPException(
            status_code=409,
            detail=f"A ficha {data.ficha} já está em processamento em outra sessão. Aguarde a conclusão antes de iniciar novamente.",
        )

    dup_sync = session.exec(
        select(ScheduledSync)
        .where(ScheduledSync.ficha == data.ficha)
        .where(ScheduledSync.session_id != session_id)
        .where(ScheduledSync.status == "PENDING")
    ).first()
    if dup_sync:
        raise HTTPException(
            status_code=409,
            detail=f"A ficha {data.ficha} já foi processada e possui uma sincronização de imagens agendada. Cancele a tarefa pendente em 'Tarefas Pendentes' antes de reprocessar.",
        )

    session_rec = session.exec(select(SessionRecord).where(SessionRecord.session_id == session_id)).first()
    if session_rec:
        session_rec.ficha = data.ficha
        session_rec.status = "PROCESSING"
        session_rec.task_id = None
        session_rec.user_id = current_user.id
        session_rec.session_url = data.url
    else:
        session_rec = SessionRecord(
            session_id=session_id,
            ficha=data.ficha,
            status="PROCESSING",
            user_id=current_user.id,
            session_url=data.url,
        )
        session.add(session_rec)
    session.commit()

    # Limpar logs e conteúdo da execução anterior
    try:
        _redis.delete(f"pipeline_logs:{session_id}")
        _redis.delete(f"ai_content:{session_id}")
        _redis.delete(f"raw_content:{session_id}")
    except Exception:
        pass

    task = process_session.delay(session_id, data.ficha, data.do_transcribe, data.do_upload_images, data.do_summary, data.do_insert_center)
    session_rec.task_id = task.id
    session.commit()

    return StartSessionResponse(message="Processamento iniciado", sessionId=session_id)


@router.post("/{session_id}/cancel")
def cancel_session(session_id: str, current_user: CurrentUserDep, session: DbSessionDep):
    session_rec = session.exec(select(SessionRecord).where(SessionRecord.session_id == session_id)).first()
    if not session_rec:
        raise HTTPException(status_code=404, detail="Sessão não encontrada")
    if session_rec.status not in ("PENDING", "PROCESSING", "SUMMARIZING", "SYNCING", "INSERTING"):
        raise HTTPException(status_code=400, detail="Sessão não está em processamento")

    task_id = session_rec.task_id
    session_rec.status = "CANCELLED"
    session.commit()

    if task_id:
        from app.core.celery_app import celery_app
        celery_app.control.revoke(task_id, terminate=False)

    return {"message": "Processamento cancelado"}


@router.post("/{session_id}/summarize")
def trigger_summarize(session_id: str, current_user: CurrentUserDep, session: DbSessionDep):
    session_rec = session.exec(select(SessionRecord).where(SessionRecord.session_id == session_id)).first()
    if not session_rec:
        raise HTTPException(status_code=404, detail="Sessão não encontrada")
    if session_rec.status not in ("COMPLETED",):
        raise HTTPException(status_code=400, detail="Sessão precisa estar COMPLETED para gerar resumo")

    session_rec.status = "SUMMARIZING"
    task = summarize_session.delay(session_id)
    session_rec.task_id = task.id
    session.commit()

    return {"message": "Geração de resumo iniciada"}


@router.post("/{session_id}/sync-images")
def trigger_sync_images(session_id: str, current_user: CurrentUserDep, session: DbSessionDep):
    session_rec = session.exec(select(SessionRecord).where(SessionRecord.session_id == session_id)).first()
    if not session_rec:
        raise HTTPException(status_code=404, detail="Sessão não encontrada")
    if session_rec.status not in ("COMPLETED",):
        raise HTTPException(status_code=400, detail="Sessão precisa estar COMPLETED para sincronizar imagens")

    ficha = session_rec.ficha or session_id
    session_rec.status = "SYNCING"
    task = sync_session_images.delay(session_id, ficha)
    session_rec.task_id = task.id
    session.commit()

    return {"message": "Sincronização de imagens iniciada"}


@router.get("/{session_id}/export")
def export_report(session_id: str, current_user: CurrentUserDep, session: DbSessionDep):
    session_rec = session.exec(select(SessionRecord).where(SessionRecord.session_id == session_id)).first()
    if not session_rec:
        raise HTTPException(status_code=404, detail="Sessão não encontrada")

    summary_rec = session.exec(select(Summary).where(Summary.session_id == session_id)).first()

    lines = []
    lines.append(f"RELATÓRIO DE ATENDIMENTO — FICHA {session_rec.ficha or session_id}")
    lines.append("=" * 60)
    lines.append("")

    if summary_rec and summary_rec.edited_summary:
        lines.append("RESUMO GERADO POR IA (EDITADO):")
        lines.append("-" * 40)
        lines.append(summary_rec.edited_summary)
        lines.append("")

    raw_content = _redis.get(f"raw_content:{session_id}") or session_rec.raw_content
    if raw_content:
        lines.append("TIMELINE COMPLETA:")
        lines.append("-" * 40)
        lines.append(raw_content)

    content = "\n".join(lines)
    safe_name = _sanitize_filename(session_rec.ficha or session_id)
    filename = f"relatorio_ficha_{safe_name}.txt"

    return PlainTextResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.delete("/{session_id}/summary")
def delete_summary(session_id: str, current_user: CurrentUserDep, session: DbSessionDep):
    summary_rec = session.exec(select(Summary).where(Summary.session_id == session_id)).first()
    if summary_rec:
        session.delete(summary_rec)
        session.commit()
    return {"message": "Resumo apagado"}


@router.get("/{session_id}/status", response_model=Any)
def get_session_status(session_id: str, current_user: CurrentUserDep, session: DbSessionDep):
    session_rec = session.exec(select(SessionRecord).where(SessionRecord.session_id == session_id)).first()
    if not session_rec:
        raise HTTPException(status_code=404, detail="Sessão não encontrada")

    summary_rec = session.exec(select(Summary).where(Summary.session_id == session_id)).first()

    try:
        logs = _redis.lrange(f"pipeline_logs:{session_id}", 0, -1)
    except Exception:
        logs = []

    has_raw_content = bool(
        _redis.exists(f"raw_content:{session_id}") or session_rec.raw_content
    )

    return {
        "sessionId": session_rec.session_id,
        "ficha": session_rec.ficha,
        "status": session_rec.status,
        "hasRawContent": has_raw_content,
        "contactName": session_rec.contact_name,
        "driveFolderUrl": session_rec.drive_folder_url,
        "centerInserted": session_rec.center_inserted,
        "centerDuplicate": session_rec.center_duplicate,
        "errorMessage": session_rec.error_message,
        "summary": {
            "editedSummary": summary_rec.edited_summary if summary_rec else None,
            "originalSummary": summary_rec.original_summary if summary_rec else None,
        } if summary_rec else None,
        "logs": logs,
    }


@router.get("/scheduled-syncs")
def list_scheduled_syncs(
    current_user: CurrentUserDep,
    session: DbSessionDep,
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    status: Optional[str] = Query(default=None),
):
    query = select(ScheduledSync)
    if status:
        query = query.where(ScheduledSync.status == status)
    query = query.order_by(col(ScheduledSync.created_at).desc())

    total = len(session.exec(query).all())
    syncs = session.exec(query.offset((page - 1) * per_page).limit(per_page)).all()

    def _fmt(dt):
        return dt.isoformat() + "Z" if dt.tzinfo is None else dt.isoformat()

    return {
        "total": total,
        "page": page,
        "perPage": per_page,
        "pages": max(1, (total + per_page - 1) // per_page),
        "items": [
            {
                "id": s.id,
                "sessionId": s.session_id,
                "ficha": s.ficha or "",
                "contactName": s.contact_name,
                "runAt": _fmt(s.run_at),
                "status": s.status,
                "errorMessage": s.error_message,
                "createdAt": _fmt(s.created_at),
            }
            for s in syncs
        ],
    }


@router.delete("/scheduled-syncs/{sync_id}")
def cancel_scheduled_sync(sync_id: str, current_user: CurrentUserDep, session: DbSessionDep):
    scheduled = session.exec(
        select(ScheduledSync).where(ScheduledSync.id == sync_id)
    ).first()
    if not scheduled:
        raise HTTPException(status_code=404, detail="Tarefa não encontrada")
    if scheduled.status != "PENDING":
        raise HTTPException(status_code=400, detail="Tarefa não está pendente")

    from app.core.celery_app import celery_app
    celery_app.control.revoke(scheduled.task_id, terminate=True)
    scheduled.status = "CANCELLED"
    session.commit()
    return {"message": "Tarefa de sincronização cancelada com sucesso"}


@router.post("/scheduled-syncs/{sync_id}/run-now")
def run_scheduled_sync_now(sync_id: str, current_user: CurrentUserDep, session: DbSessionDep):
    scheduled = session.exec(
        select(ScheduledSync).where(ScheduledSync.id == sync_id)
    ).first()
    if not scheduled:
        raise HTTPException(status_code=404, detail="Tarefa não encontrada")
    if scheduled.status != "PENDING":
        raise HTTPException(status_code=400, detail="Tarefa não está pendente")

    from app.core.celery_app import celery_app
    celery_app.control.revoke(scheduled.task_id, terminate=True)
    scheduled.status = "CANCELLED"

    task = sync_session_images.delay(scheduled.session_id, scheduled.ficha or "")

    session_rec = session.exec(
        select(SessionRecord).where(SessionRecord.session_id == scheduled.session_id)
    ).first()
    if session_rec and session_rec.status == "COMPLETED":
        session_rec.status = "SYNCING"
        session_rec.task_id = task.id

    session.commit()
    return {"message": "Coleta de imagens iniciada imediatamente"}


class SaveDraftRequest(BaseModel):
    summaryText: str


@router.put("/{session_id}/summary")
def save_draft_summary(session_id: str, data: SaveDraftRequest, current_user: CurrentUserDep, session: DbSessionDep):
    summary_rec = session.exec(select(Summary).where(Summary.session_id == session_id)).first()
    if not summary_rec:
        raise HTTPException(status_code=404, detail="Resumo não encontrado para esta sessão")
    summary_rec.edited_summary = data.summaryText
    session.commit()
    return {"message": "Rascunho do resumo salvo com sucesso"}


@router.get("/{session_id}/report-html", response_class=HTMLResponse)
def report_html(
    session_id: str,
    current_user: CurrentUserDep,
    session: DbSessionDep,
    public_only: bool = Query(default=False),
    download: bool = Query(default=False, description="true = baixa o PDF gerado no servidor"),
):
    session_rec = session.exec(select(SessionRecord).where(SessionRecord.session_id == session_id)).first()
    if not session_rec:
        raise HTTPException(status_code=404, detail="Sessão não encontrada")

    summary_rec = session.exec(select(Summary).where(Summary.session_id == session_id)).first()
    summary_text = (summary_rec.edited_summary or summary_rec.original_summary or "") if summary_rec else ""

    if public_only and summary_text:
        counter = 0
        renumbered = []
        for ln in summary_text.split("\n"):
            if not ln.strip():
                continue
            if "— PÚBLICA —" in ln:
                counter += 1
                ln = re.sub(r'^\d+\.', f'{counter}.', ln, count=1)
                renumbered.append(ln)
        summary_text = "\n".join(renumbered)

    raw_content = _redis.get(f"raw_content:{session_id}")
    ficha = session_rec.ficha or session_id

    # Dados estruturados do Center (enriquece o relatório)
    raw_center, center_error = _fetch_center_data(ficha)
    center_data = _format_center_data(raw_center)
    center_data.setdefault("numero_ficha", ficha)
    for _k, _v in _emissao_fields().items():
        center_data.setdefault(_k, _v)

    center_notice_html = _center_notice_block(center_error) if center_error else ""

    # Seção de análise IA (HTML puro, inserido sem escaping)
    ai_summary_html = ""
    if summary_text:
        summary_lines = [ln.strip() for ln in summary_text.strip().split("\n") if ln.strip()]
        # Resumo único: exibe só o texto, sem número, data, hora e tipo
        if len(summary_lines) == 1:
            summary_lines[0] = re.sub(
                r'^\d+\.\s+\d{2}/\d{2}/\d{4},?\s+\d{2}:\d{2}(?::\d{2})?\s*—\s*PÚBLICA\s*—\s*',
                '', summary_lines[0], count=1,
            )
        lines_html = "".join(_summary_line_html(ln) for ln in summary_lines)
        if lines_html:
            ai_summary_html = (
                _section_header("05", "An&aacute;lise do atendimento (IA)")
                + f'<div class="text-box">{lines_html}</div>'
            )

    # Pasta do Drive
    drive_folder_html = ""
    drive_url = session_rec.drive_folder_url
    if drive_url and "mock" not in drive_url:
        drive_folder_html = _drive_folder_block(drive_url)

    # Inserir seções raw e preencher campos de dados
    html_content = _REPORT_TEMPLATE.replace("__CENTER_NOTICE__", center_notice_html)
    html_content = html_content.replace("__DRIVE_FOLDER__", drive_folder_html)
    html_content = html_content.replace("__AI_SUMMARY__", ai_summary_html)
    html_content = html_content.replace("__TIMELINE__", "")
    html_content = _fill_template(html_content, center_data)
    # O <title> vira o nome sugerido ao "Salvar como PDF" — já sai com o número da ficha
    pdf_title = f"{ficha} - Público" if public_only else ficha
    html_content = html_content.replace("__PDF_TITLE__", escape(pdf_title))

    if download:
        filename = f"{_sanitize_filename(ficha)}{' - Público' if public_only else ''}.pdf"
        return _pdf_attachment(_render_report_pdf(html_content), filename)
    return HTMLResponse(content=html_content)



@router.get("/report-by-ficha", response_class=HTMLResponse)
async def report_by_ficha(
    current_user: CurrentUserDep,
    ficha: str = Query(..., description="Número da ficha"),
    drive_folder_url: Optional[str] = Query(default=None, description="URL da pasta no Google Drive"),
    download: bool = Query(default=False, description="true = baixa o PDF gerado no servidor"),
):
    """Gera relatório HTML a partir apenas do número da ficha (sem sessão Helena)."""

    # 1. Dados cadastrais do Center
    raw_center, center_error = _fetch_center_data(ficha)
    center_data = _format_center_data(raw_center)
    center_data.setdefault("numero_ficha", ficha)
    for _k, _v in _emissao_fields().items():
        center_data.setdefault(_k, _v)

    center_notice_html = _center_notice_block(center_error) if center_error else ""

    # 2. Ocorrências do Center
    occurrences_html = ""
    try:
        occurrences = await get_existing_occurrences(ficha)
        if occurrences:
            rows_html = ""
            for occ in occurrences:
                tipo = occ.get("tipo") or "—"
                # Relatório do cliente: exibir somente ocorrências PÚBLICAS.
                # Ocorrências INTERNAS (uso administrativo) não devem vazar para o cliente.
                if tipo.upper() != "PÚBLICA":
                    continue
                datahora = occ.get("datahora") or occ.get("data_hora") or occ.get("data") or "—"
                descricao = occ.get("descricao") or occ.get("ocorrencia") or "—"
                usuario = occ.get("usuario") or occ.get("nome_usuario") or ""

                # Formatar data se vier em ISO
                try:
                    dt = datetime.fromisoformat(str(datahora).split(".")[0])
                    datahora = dt.strftime("%d/%m/%Y %H:%M")
                except Exception:
                    pass

                usuario_html = f' <span class="occ-user">({escape(str(usuario))})</span>' if usuario else ""

                rows_html += (
                    '<div class="occ-row">'
                    f'<div class="occ-date">{escape(str(datahora))}{usuario_html}</div>'
                    '<div style="flex:1;">'
                    f'<span class="occ-badge">{escape(str(tipo))}</span>'
                    f'<span>{escape(str(descricao))}</span>'
                    '</div></div>'
                )

            if rows_html:
                occurrences_html = (
                    _section_header("05", "Ocorr&ecirc;ncias registradas no Center")
                    + f'<div class="text-box">{rows_html}</div>'
                )
    except Exception as exc:
        occurrences_html = (
            _section_header("05", "Ocorr&ecirc;ncias registradas no Center")
            + f'<div class="text-box" style="color:#856404;">&#9888; Erro ao buscar ocorr&ecirc;ncias: {escape(str(exc))}</div>'
        )

    # 3. Link do Google Drive
    drive_folder_html = ""
    if drive_folder_url:
        drive_folder_html = _drive_folder_block(drive_folder_url)

    # 4. Montar HTML usando o template existente
    html_content = _REPORT_TEMPLATE.replace("__CENTER_NOTICE__", center_notice_html)
    html_content = html_content.replace("__DRIVE_FOLDER__", drive_folder_html)
    html_content = html_content.replace("__AI_SUMMARY__", occurrences_html)
    html_content = html_content.replace("__TIMELINE__", "")
    html_content = _fill_template(html_content, center_data)
    html_content = html_content.replace("__PDF_TITLE__", escape(ficha))

    if download:
        pdf = await run_in_threadpool(_render_report_pdf, html_content)
        return _pdf_attachment(pdf, f"{_sanitize_filename(ficha)}.pdf")
    return HTMLResponse(content=html_content)


@router.get("/{session_id}/debug-messages")
async def debug_messages(session_id: str, current_user: AdminUserDep):
    messages = await fetch_session_messages(session_id)
    if not messages:
        raise HTTPException(status_code=404, detail="Nenhuma mensagem encontrada")

    tz = ZoneInfo("America/Cuiaba")
    textos = []
    for msg in messages:
        if msg.get("type") != "TEXT" or not msg.get("text"):
            continue

        raw_ts = msg.get("createdAt") or msg.get("timestamp", "")
        try:
            dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=ZoneInfo("UTC"))
            dt = dt.astimezone(tz)
            data_hora = dt.strftime("%d/%m/%Y, %H:%M:%S")
        except Exception:
            data_hora = raw_ts

        direction = msg.get("direction", "")
        if direction == "TO_HUB":
            quem = "operador"
        elif direction == "FROM_HUB":
            quem = "prestador"
        else:
            quem = "desconhecido"

        textos.append({
            "dataHora": data_hora,
            "quem": quem,
            "texto": msg.get("text", ""),
            "_raw_createdAt": raw_ts,
            "_raw_direction": direction,
        })

    texto_para_ia = "\n".join(
        f"[{m['dataHora']}] [{m['quem']}] {m['texto']}" for m in textos
    )

    return JSONResponse({
        "sessionId": session_id,
        "totalMensagens": len(messages),
        "totalMensagensTexto": len(textos),
        "mensagens": textos,
        "textoParaIA": texto_para_ia,
    })
