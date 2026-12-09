from fastapi import APIRouter, Query
from sqlmodel import select, desc, col, func, or_
from typing import Annotated, Any, Optional
import json

from app.core.security import DbSessionDep, AdminUserDep
from app.models.domain import AuditLog, User

router = APIRouter()

# Logs de auditoria expõem IPs e ações de todos os usuários — restrito a ADMIN.
@router.get("", response_model=Any)
def get_audit_logs(
    current_user: AdminUserDep,
    session: DbSessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=200)] = 50,
    search: Annotated[Optional[str], Query(max_length=200)] = None,
):
    """Logs de auditoria paginados (mais recentes primeiro). `search` filtra por
    ficha, sessão, ação ou nome do operador (contém, sem diferenciar maiúsculas)."""
    filters = []
    if search and search.strip():
        term = f"%{search.strip()}%"
        operadores = select(User.id).where(col(User.name).ilike(term))
        filters.append(or_(
            col(AuditLog.ficha).ilike(term),
            col(AuditLog.session_id).ilike(term),
            col(AuditLog.action).ilike(term),
            col(AuditLog.user_id).in_(operadores),
        ))

    total = session.exec(select(func.count()).select_from(AuditLog).where(*filters)).one()
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)

    statement = (
        select(AuditLog).where(*filters)
        .order_by(desc(AuditLog.created_at))
        .offset((page - 1) * per_page).limit(per_page)
    )
    logs = session.exec(statement).all()

    user_ids = {log.user_id for log in logs if log.user_id}
    users = {
        u.id: u.name
        for u in session.exec(select(User).where(col(User.id).in_(user_ids))).all()
    } if user_ids else {}

    result = []
    for log in logs:
        payload_data = log.payload
        if payload_data and isinstance(payload_data, str):
            try:
                payload_data = json.loads(payload_data)
            except Exception:
                pass

        if log.user_id:
            user_name = users.get(log.user_id)
        elif isinstance(payload_data, dict) and payload_data.get("email"):
            user_name = f"{payload_data['email']} (não autenticado)"  # login recusado
        else:
            user_name = "Não autenticado"

        result.append({
            "id": log.id,
            "user_id": log.user_id,
            "user_name": user_name,
            "action": log.action,
            "endpoint": log.endpoint,
            "session_id": log.session_id,
            "ficha": log.ficha,
            "status": log.status,
            "error": log.error,
            "ip": log.ip,
            "payload": payload_data,
            "created_at": log.created_at.isoformat()
        })

    return {"data": result, "total": total, "page": page, "perPage": per_page, "pages": pages}
