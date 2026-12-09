"""
Geração do DOCX do Gerador de Relatórios (layout portado do gerador BRK original)
e conversão para PDF via LibreOffice headless.

Estrutura do documento:
- Cabeçalho: logo do modelo, centralizado
- Página 1: dados da ficha, por seção (rótulo em negrito: valor)
- Página 2: descrição da ocorrência (texto revisado pelo operador)
- Páginas 3+: registros fotográficos, em pares, com legenda numerada
- Rodapé: endereço do modelo, com borda superior

As margens e medidas das tabelas espelham o layout oficial — mexer com cuidado.
"""

import io
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL
from docx.image.exceptions import UnrecognizedImageError
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.oxml.shared import OxmlElement
from docx.shared import Cm, Inches, Pt, RGBColor
from PIL import Image as PILImage

from app.services.gerador.modelos import ModeloRelatorio

TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "templates", "gerador")

_COR_TEXTO = (0x33, 0x33, 0x33)
_COR_LEGENDA = (0xFF, 0xFF, 0xFF)
_FUNDO_LEGENDA = "262626"


@dataclass
class Foto:
    conteudo: bytes
    legenda: str = ""


def _set_run_font(run, font_name="Arial", font_size=9, bold=False, color=None):
    run.font.name = font_name
    run.font.size = Pt(font_size)
    run.font.bold = bold
    if color:
        run.font.color.rgb = RGBColor(*color)


def _add_header_logo(doc, modelo: ModeloRelatorio):
    header = doc.sections[0].header
    header.is_linked_to_previous = False
    paragraph = header.paragraphs[0]
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER

    logo_path = os.path.join(TEMPLATES_DIR, modelo.logo)
    if modelo.logo and os.path.exists(logo_path):
        paragraph.add_run().add_picture(logo_path, width=Inches(1.2))


def _add_footer(doc, modelo: ModeloRelatorio):
    footer = doc.sections[0].footer
    footer.is_linked_to_previous = False
    paragraph = footer.paragraphs[0]
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER

    # Borda superior do rodapé
    paragraph._p.get_or_add_pPr().append(parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        '<w:top w:val="single" w:sz="4" w:space="1" w:color="auto"/>'
        "</w:pBdr>"
    ))

    for i, line in enumerate(modelo.rodape.split("\n")):
        if i > 0:
            paragraph.add_run().add_break()
        _set_run_font(paragraph.add_run(line), "Arial", 9, color=_COR_TEXTO)


def _add_section_title(doc, title: str):
    """Título de seção: Arial 22,5pt, cor #333333."""
    run = doc.add_paragraph().add_run(title)
    _set_run_font(run, "Arial", 22.5, bold=False, color=_COR_TEXTO)


def _add_field_block(doc, fields: list[tuple[str, str]]):
    """Bloco "Rótulo: valor", um campo por linha. Arial 9pt, cor #333333."""
    p = doc.add_paragraph()
    for i, (label, valor) in enumerate(fields):
        if i > 0:
            p.add_run().add_break()
        _set_run_font(p.add_run(label), "Arial", 9, bold=True, color=_COR_TEXTO)
        _set_run_font(p.add_run(f": {valor}"), "Arial", 9, bold=False, color=_COR_TEXTO)


def _add_centered_title(doc, title: str):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _set_run_font(p.add_run(title), "Arial", 14, bold=True)


def _add_description_text(doc, text: str):
    """Texto da descrição: Calibri 11pt. Cada bloco separado por linha em branco vira um parágrafo."""
    for para_text in text.strip().split("\n\n"):
        para_text = para_text.strip()
        if para_text:
            _set_run_font(doc.add_paragraph().add_run(para_text), "Calibri", 11, bold=False)


def _remove_table_margins(table):
    """Zera as margens internas das células para a imagem encostar nas bordas."""
    tblCellMar = OxmlElement("w:tblCellMar")
    for attr in ("top", "bottom", "start", "end"):
        node = OxmlElement(f"w:{attr}")
        node.set(qn("w:w"), "0")
        node.set(qn("w:type"), "dxa")
        tblCellMar.append(node)
    table._tbl.tblPr.append(tblCellMar)


def _add_picture_safe(run, conteudo: bytes, width):
    """Insere a imagem tratando DPI zerado nos metadados (comum em fotos de celular/WhatsApp),
    que faz o python-docx estourar ZeroDivisionError ao calcular o tamanho físico, e formatos
    que o Word não aceita (ex.: WEBP vindo do Drive): nos dois casos regrava como JPEG."""
    try:
        run.add_picture(io.BytesIO(conteudo), width=width)
    except (ZeroDivisionError, UnrecognizedImageError):
        buf = io.BytesIO()
        with PILImage.open(io.BytesIO(conteudo)) as img:
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            img.save(buf, format="JPEG", dpi=(96, 96), quality=90)
        buf.seek(0)
        run.add_picture(buf, width=width)


def _centered_cell_paragraph(cell):
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    para = cell.paragraphs[0]
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    return para


def _fill_caption_cell(cell, texto: str):
    run = _centered_cell_paragraph(cell).add_run(texto)
    _set_run_font(run, "Calibri", 11, bold=True, color=_COR_LEGENDA)
    cell._tc.get_or_add_tcPr().append(
        parse_xml(f'<w:shd {nsdecls("w")} w:fill="{_FUNDO_LEGENDA}" w:val="clear"/>')
    )


def _add_photos_section(doc, titulo: str, fotos: list[Foto]):
    """Registros fotográficos em pares (tabela 2x2: fotos + legenda mesclada);
    a última foto, se sobrar, ocupa a largura toda."""
    doc.add_page_break()
    _set_run_font(doc.add_paragraph().add_run(titulo), "Arial", 14, bold=True)

    anexo_num = 1
    i = 0
    while i < len(fotos):
        doc.add_paragraph()  # espaço

        if i + 1 < len(fotos):
            leg1, leg2 = fotos[i].legenda.strip(), fotos[i + 1].legenda.strip()
            if leg1 and leg2:
                legenda = f"{leg1} / {leg2}" if leg1 != leg2 else leg1
            else:
                legenda = leg1 or leg2
            texto = f"Anexos {anexo_num} e {anexo_num + 1}" + (f" – {legenda}" if legenda else "")

            table = doc.add_table(rows=2, cols=2, style="Table Grid")
            table.autofit = False
            _remove_table_margins(table)
            # Duas colunas de 7,75cm (metade dos 15,5cm úteis)
            for col in table.columns:
                for cell in col.cells:
                    cell.width = Cm(7.75)

            for col_idx, foto in enumerate((fotos[i], fotos[i + 1])):
                run = _centered_cell_paragraph(table.cell(0, col_idx)).add_run()
                # 7,65cm: quase a largura da célula sem estourar a borda
                _add_picture_safe(run, foto.conteudo, Cm(7.65))

            cell_legenda = table.cell(1, 0)
            cell_legenda.merge(table.cell(1, 1))
            _fill_caption_cell(cell_legenda, texto)

            anexo_num += 2
            i += 2
        else:
            legenda = fotos[i].legenda.strip()
            texto = f"Anexo {anexo_num}" + (f" – {legenda}" if legenda else "")

            table = doc.add_table(rows=2, cols=1, style="Table Grid")
            table.autofit = False
            _remove_table_margins(table)
            for cell in table.columns[0].cells:
                cell.width = Cm(15.5)

            run = _centered_cell_paragraph(table.cell(0, 0)).add_run()
            _add_picture_safe(run, fotos[i].conteudo, Cm(15.4))
            _fill_caption_cell(table.cell(1, 0), texto)

            anexo_num += 1
            i += 1

        doc.add_paragraph()  # espaço entre tabelas


def gerar_docx(modelo: ModeloRelatorio, dados: dict, descricao: str, fotos: list[Foto]) -> bytes:
    doc = Document()

    # Margens exatas do modelo original
    section = doc.sections[0]
    section.top_margin = Cm(2.99)
    section.bottom_margin = Cm(3.0)
    section.left_margin = Cm(3.0)
    section.right_margin = Cm(2.5)

    _add_header_logo(doc, modelo)
    _add_footer(doc, modelo)

    # Página 1: dados da ficha
    for secao in modelo.secoes:
        _add_section_title(doc, secao.titulo)
        _add_field_block(doc, [(c.rotulo, str(dados.get(c.chave) or "")) for c in secao.campos])

    # Página 2: descrição da ocorrência
    doc.add_page_break()
    _add_centered_title(doc, modelo.titulo_descricao)
    _add_description_text(doc, descricao)

    # Páginas 3+: registros fotográficos
    if fotos:
        _add_photos_section(doc, modelo.titulo_fotos, fotos)

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def _soffice_bin() -> str | None:
    return shutil.which("soffice") or shutil.which("libreoffice")


def converter_docx_para_pdf(docx: bytes, timeout: int = 120) -> bytes:
    """Converte DOCX em PDF com LibreOffice headless.

    Cada conversão usa um perfil próprio (-env:UserInstallation): o LibreOffice
    não aceita duas instâncias com o mesmo perfil, e várias pessoas podem gerar
    PDF ao mesmo tempo."""
    soffice = _soffice_bin()
    if not soffice:
        raise RuntimeError("LibreOffice não instalado no servidor — geração de PDF indisponível")

    with tempfile.TemporaryDirectory(prefix="gerador_") as tmpdir:
        docx_path = os.path.join(tmpdir, "relatorio.docx")
        pdf_path = os.path.join(tmpdir, "relatorio.pdf")
        profile_uri = "file://" + os.path.join(tmpdir, "lo_profile").replace("\\", "/")
        with open(docx_path, "wb") as f:
            f.write(docx)

        try:
            result = subprocess.run(
                [
                    soffice, "--headless", "--norestore", "--nolockcheck",
                    f"-env:UserInstallation={profile_uri}",
                    "--convert-to", "pdf", "--outdir", tmpdir, docx_path,
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError("LibreOffice excedeu o tempo limite na conversão para PDF")

        if result.returncode != 0 or not os.path.exists(pdf_path):
            detalhe = (result.stderr or result.stdout or "").strip()[:500]
            raise RuntimeError(f"LibreOffice falhou na conversão para PDF: {detalhe or 'PDF não gerado'}")

        with open(pdf_path, "rb") as f:
            return f.read()
