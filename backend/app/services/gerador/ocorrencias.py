"""
Ocorrências da ficha no Center usadas como base para a descrição do relatório.

Reaproveita `center_service.get_existing_occurrences` (mesmo identificador
CENTER_IDENTIFICADOR_OCORRENCIAS; sem ele, modo mock → nenhuma ocorrência).
"""

from datetime import datetime

from app.services.center_service import get_existing_occurrences

# Movimentações automáticas de sistema que não descrevem o atendimento
_DESCRICOES_IGNORAR = (
    "INCLUSÃO FICHA DE ATENDIMENTO",
    "INCLUSAO FICHA DE ATENDIMENTO",
    "AVANÇO DE SITUAÇÃO",
    "AVANCO DE SITUACAO",
)


def _data_lancamento(oc: dict) -> str:
    return str(oc.get("datalancamento") or oc.get("datahora") or oc.get("data") or "")


def _fmt_data(valor: str) -> str:
    try:
        return datetime.fromisoformat(valor.split(".")[0]).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return valor


async def buscar_ocorrencias_relevantes(ficha: str) -> list[dict]:
    """Ocorrências PÚBLICAS e INTERNAS com conteúdo descritivo, em ordem cronológica."""
    ocorrencias = await get_existing_occurrences(ficha)
    relevantes = []
    for oc in ocorrencias:
        tipo = (oc.get("tipo") or "").upper()
        if tipo in ("AUTOMÁTICO", "AUTOMATICO"):
            continue
        descricao = (oc.get("descricao") or "").upper().strip()
        if not descricao or any(d in descricao for d in _DESCRICOES_IGNORAR):
            continue
        relevantes.append(oc)
    relevantes.sort(key=_data_lancamento)
    return relevantes


def formatar_ocorrencias_para_ia(ocorrencias: list[dict]) -> str:
    linhas = []
    for oc in ocorrencias:
        data = _fmt_data(_data_lancamento(oc))
        tipo = oc.get("tipo") or ""
        usuario = oc.get("usuario_lancamento_nome") or oc.get("usuario") or ""
        descricao = (oc.get("descricao") or "").strip()
        linhas.append(f"[{data}] ({tipo}) {usuario}: {descricao}")
    return "\n".join(linhas)
