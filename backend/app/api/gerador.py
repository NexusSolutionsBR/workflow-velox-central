"""
Gerador de Relatórios (antigo sistema separado "gerador de relatorios").

Fluxo: o operador escolhe o modelo e informa a ficha (campos do Center pré-preenchidos
→ /ficha), cola o texto da ficha (→ /analisar), gera a descrição com IA a partir das
ocorrências do Center (→ /resumo), recebe as fotos da pasta da ficha no Drive
(→ /drive/fotos), pode anexar outras e baixa o DOCX ou PDF (→ /documento).
Nada é persistido: o documento é montado na hora com o que vem da tela.
"""

import json
import unicodedata
from datetime import datetime
from typing import Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel

from app.agents.gerador_agent import gerar_descricao
from app.core.security import CurrentUserDep
from app.services.center_service import IBGE_UF, fetch_ficha_data
from app.services.gerador import drive_fotos
from app.services.gerador.documento import Foto, converter_docx_para_pdf, gerar_docx
from app.services.gerador.modelos import MODELOS, ModeloRelatorio, get_modelo
from app.services.gerador.ocorrencias import buscar_ocorrencias_relevantes, formatar_ocorrencias_para_ia
from app.services.gerador.parser import parse_texto_ficha

router = APIRouter()

MAX_FOTOS = 80
MAX_BYTES_FOTO = 20 * 1024 * 1024  # 20 MB
_TIPOS_IMAGEM = {"image/jpeg", "image/jpg", "image/png"}
_MEDIA_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}


def _modelo_ou_404(modelo_id: str) -> ModeloRelatorio:
    modelo = get_modelo(modelo_id)
    if not modelo:
        raise HTTPException(status_code=404, detail=f"Modelo de relatório não encontrado: {modelo_id}")
    return modelo


def _nome_arquivo(modelo: ModeloRelatorio, dados: dict, ficha: str, ext: str) -> str:
    """Ex.: "EGJ7201 - BRK 25_06_2026.docx" (placa; cai para o nº da ficha)."""
    base = str(dados.get(modelo.campo_nome_arquivo) or "").strip() if modelo.campo_nome_arquivo else ""
    base = base or ficha.strip() or "relatorio"
    base = "".join(c for c in base if c.isalnum() or c in " -_.").strip() or "relatorio"
    data = datetime.now(ZoneInfo("America/Cuiaba")).strftime("%d_%m_%Y")
    return f"{base} - {modelo.nome} {data}.{ext}"


def _anexo(conteudo: bytes, filename: str, media_type: str) -> Response:
    # filename* (UTF-8) tem prioridade nos navegadores; filename= é o fallback sem acento
    ascii_name = unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode() or "relatorio"
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
    return Response(content=conteudo, media_type=media_type, headers={"Content-Disposition": disposition})


@router.get("/modelos")
def listar_modelos(current_user: CurrentUserDep):
    return [m.to_dict() for m in MODELOS.values()]


def _formatar_center(valor, formato: str) -> str:
    if valor is None or str(valor).strip() == "":
        return ""
    if formato == "uf":
        return IBGE_UF.get(valor, str(valor)) if isinstance(valor, int) else str(valor)
    if formato == "hora":
        try:
            return datetime.fromisoformat(str(valor).split(".")[0]).strftime("%H:%M")
        except ValueError:
            return str(valor)
    return str(valor).strip()


@router.get("/ficha")
async def dados_da_ficha(
    current_user: CurrentUserDep,
    ficha: str = Query(..., min_length=1),
    modelo: str = Query(...),
):
    """Campos do modelo que o Center já tem (o restante vem do texto colado)."""
    modelo_rel = _modelo_ou_404(modelo)
    dados_center, erro = await run_in_threadpool(fetch_ficha_data, ficha.strip())
    if erro:
        return {"dados": {}, "erro": erro}
    dados = {
        chave: _formatar_center(dados_center.get(campo_center), formato)
        for chave, campo_center, formato in modelo_rel.campos_center
    }
    return {"dados": {k: v for k, v in dados.items() if v}, "erro": None}


@router.get("/drive/fotos")
async def fotos_do_drive(current_user: CurrentUserDep, ficha: str = Query(..., min_length=1)):
    """Fotos da pasta da ficha no Drive, em ordem cronológica."""
    try:
        return await run_in_threadpool(drive_fotos.listar_fotos, ficha.strip())
    except drive_fotos.DriveIndisponivel as exc:
        return {"pasta": None, "fotos": [], "erro": str(exc)}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Erro ao consultar o Google Drive: {exc}")


@router.get("/drive/fotos/{file_id}")
async def foto_do_drive(file_id: str, current_user: CurrentUserDep, ficha: str = Query(..., min_length=1)):
    """Imagem (prévia na tela). Só serve arquivos da pasta da própria ficha."""
    try:
        mime = await run_in_threadpool(drive_fotos.mime_permitido, ficha.strip(), file_id)
        if not mime:
            raise HTTPException(status_code=404, detail="Foto não encontrada na pasta da ficha")
        conteudo = await run_in_threadpool(drive_fotos.baixar_foto, file_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Erro ao baixar a foto do Drive: {exc}")
    return Response(content=conteudo, media_type=mime, headers={"Cache-Control": "private, max-age=3600"})


class AnalisarRequest(BaseModel):
    modelo: str
    texto: str


@router.post("/analisar")
def analisar_ficha(data: AnalisarRequest, current_user: CurrentUserDep):
    modelo = _modelo_ou_404(data.modelo)
    if not data.texto.strip():
        raise HTTPException(status_code=400, detail="Cole o texto da ficha primeiro")
    dados = parse_texto_ficha(data.texto, modelo)
    return {"dados": dados, "encontrados": sum(1 for v in dados.values() if v)}


class ResumoRequest(BaseModel):
    modelo: str
    ficha: str
    dados: dict[str, str] = {}


@router.post("/resumo")
async def gerar_resumo(data: ResumoRequest, current_user: CurrentUserDep):
    modelo = _modelo_ou_404(data.modelo)
    ficha = data.ficha.strip()
    if not ficha:
        raise HTTPException(status_code=400, detail="Informe o número da ficha")

    try:
        ocorrencias = await buscar_ocorrencias_relevantes(ficha)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Erro ao consultar ocorrências no Center: {exc}")

    if not ocorrencias:
        return {
            "status": "warning",
            "mensagem": "Nenhuma ocorrência relevante encontrada para esta ficha no Center.",
            "resumo": "",
            "totalOcorrencias": 0,
        }

    texto_ocorrencias = formatar_ocorrencias_para_ia(ocorrencias)
    try:
        resumo = await run_in_threadpool(gerar_descricao, modelo, texto_ocorrencias, data.dados)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Erro ao gerar o texto com IA: {exc}")

    return {"status": "success", "resumo": resumo, "totalOcorrencias": len(ocorrencias)}


@router.post("/documento")
async def gerar_documento(
    current_user: CurrentUserDep,
    modelo: str = Form(...),
    resumo: str = Form(...),
    dados: str = Form("{}"),
    ficha: str = Form(""),
    formato: Literal["docx", "pdf"] = Form("docx"),
    itens: str = Form(
        "[]",
        description='JSON, na ordem do documento: [{"origem": "drive", "id": "...", "legenda": "..."} '
                    'ou {"origem": "upload", "legenda": "..."}]. Os "upload" consomem `fotos` em ordem.',
    ),
    fotos: list[UploadFile] = File(default=[]),
):
    modelo_rel = _modelo_ou_404(modelo)
    ficha = ficha.strip()
    if not resumo.strip():
        raise HTTPException(status_code=400, detail="A descrição da ocorrência está vazia")

    try:
        dados_ficha = json.loads(dados or "{}")
        lista_itens = json.loads(itens or "[]")
        if not isinstance(dados_ficha, dict) or not isinstance(lista_itens, list):
            raise ValueError
        if any(not isinstance(it, dict) or it.get("origem") not in ("drive", "upload") for it in lista_itens):
            raise ValueError
    except ValueError:
        raise HTTPException(status_code=400, detail="Dados da ficha ou lista de fotos em formato inválido")

    if len(lista_itens) > MAX_FOTOS:
        raise HTTPException(status_code=400, detail=f"Máximo de {MAX_FOTOS} fotos por relatório")
    if sum(1 for it in lista_itens if it["origem"] == "upload") != len(fotos):
        raise HTTPException(status_code=400, detail="Quantidade de fotos enviadas não confere com a lista")

    # Fotos do Drive: só as da pasta da ficha, baixadas em paralelo
    drive_ids = [str(it.get("id") or "") for it in lista_itens if it["origem"] == "drive"]
    conteudos_drive: dict[str, bytes] = {}
    if drive_ids:
        if not ficha:
            raise HTTPException(status_code=400, detail="Informe a ficha para usar as fotos do Drive")
        try:
            for file_id in drive_ids:
                if not await run_in_threadpool(drive_fotos.mime_permitido, ficha, file_id):
                    raise HTTPException(status_code=400, detail="Foto do Drive fora da pasta da ficha")
            conteudos_drive = await run_in_threadpool(drive_fotos.baixar_fotos, drive_ids)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Erro ao baixar as fotos do Drive: {exc}")

    fotos_doc: list[Foto] = []
    uploads = iter(fotos)
    for item in lista_itens:
        legenda = str(item.get("legenda") or "")
        if item["origem"] == "drive":
            fotos_doc.append(Foto(conteudo=conteudos_drive[str(item["id"])], legenda=legenda))
            continue
        upload = next(uploads)
        if (upload.content_type or "").lower() not in _TIPOS_IMAGEM:
            raise HTTPException(status_code=400, detail=f"Formato não suportado em {upload.filename}: use JPG ou PNG")
        conteudo = await upload.read(MAX_BYTES_FOTO + 1)
        if len(conteudo) > MAX_BYTES_FOTO:
            raise HTTPException(status_code=400, detail=f"A foto {upload.filename} passa de 20 MB")
        fotos_doc.append(Foto(conteudo=conteudo, legenda=legenda))

    try:
        docx = await run_in_threadpool(gerar_docx, modelo_rel, dados_ficha, resumo, fotos_doc)
        conteudo = docx if formato == "docx" else await run_in_threadpool(converter_docx_para_pdf, docx)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Erro ao gerar o documento: {exc}")

    filename = _nome_arquivo(modelo_rel, dados_ficha, ficha, formato)
    return _anexo(conteudo, filename, _MEDIA_TYPES[formato])
