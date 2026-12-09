"""
Geração do DOCX do Gerador de Relatórios. Um layout por cliente (`ModeloRelatorio.layout`):

- "brk": documento montado do zero (logo no cabeçalho e rodapé desenhados pelo código),
  porte do gerador BRK original.
- "buonny" / "opentech": partem do papel timbrado do cliente (`ModeloRelatorio.papel_timbrado`),
  um DOCX sem corpo tirado do relatório oficial — cabeçalho, rodapé, margens, estilos e tema
  ficam idênticos ao original. O código só escreve o corpo, com as medidas mapeadas do original.

Estrutura comum: página 1 com os dados da ficha por seção, página 2 com a descrição da
ocorrência, páginas 3+ com os registros fotográficos.

As medidas (twips/EMU), fontes e espaçamentos espelham os relatórios oficiais — mexer com cuidado.
"""

import io
import os
from dataclasses import dataclass

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.image.exceptions import UnrecognizedImageError
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.oxml.shared import OxmlElement
from docx.shared import Cm, Emu, Inches, Pt, RGBColor, Twips
from PIL import Image as PILImage
from PIL import ImageOps

from app.services.gerador.modelos import ModeloRelatorio

TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "templates", "gerador")


@dataclass
class Foto:
    conteudo: bytes
    legenda: str = ""


# ═════════════════════════════════ Comum ═════════════════════════════════

def _legenda_grupo(fotos: list[Foto]) -> str:
    """Legenda de um grupo de fotos: as legendas distintas, unidas por " / "."""
    legendas: list[str] = []
    for foto in fotos:
        leg = foto.legenda.strip()
        if leg and leg not in legendas:
            legendas.append(leg)
    return " / ".join(legendas)


def _preparar_imagem(conteudo: bytes, forcar: bool = False) -> tuple[bytes, int, int]:
    """Devolve (bytes, largura, altura) prontos para o Word.

    Regrava como JPEG quando o Word não aceitaria a imagem como veio: formato não suportado
    (ex.: WEBP vindo do Drive), DPI zerado nos metadados (comum em fotos de celular/WhatsApp,
    faz o python-docx estourar ZeroDivisionError) ou rotação só no EXIF (o Word ignora o EXIF
    e a foto sairia deitada)."""
    with PILImage.open(io.BytesIO(conteudo)) as img:
        orientacao = img.getexif().get(0x0112, 1)
        dpi = img.info.get("dpi")
        precisa_regravar = (
            forcar
            or img.format not in ("JPEG", "PNG", "GIF", "BMP")
            or orientacao != 1
            or (dpi is not None and (not dpi[0] or not dpi[1]))
        )
        if not precisa_regravar:
            return conteudo, img.width, img.height

        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", dpi=(96, 96), quality=90)
        return buf.getvalue(), img.width, img.height


def _add_picture_safe(run, conteudo: bytes, width):
    """Imagem com largura fixa (altura proporcional)."""
    try:
        run.add_picture(io.BytesIO(conteudo), width=width)
    except (ZeroDivisionError, UnrecognizedImageError):
        dados, _, _ = _preparar_imagem(conteudo, forcar=True)
        run.add_picture(io.BytesIO(dados), width=width)


def _add_picture_contida(run, conteudo: bytes, max_largura: int, max_altura: int):
    """Imagem do maior tamanho que cabe na caixa max_largura × max_altura (EMU), sem distorcer."""
    dados, largura_px, altura_px = _preparar_imagem(conteudo)
    escala = min(max_largura / largura_px, max_altura / altura_px)
    tamanho = {"width": Emu(int(largura_px * escala)), "height": Emu(int(altura_px * escala))}
    try:
        run.add_picture(io.BytesIO(dados), **tamanho)
    except (ZeroDivisionError, UnrecognizedImageError):
        dados, _, _ = _preparar_imagem(conteudo, forcar=True)
        run.add_picture(io.BytesIO(dados), **tamanho)


def _ppr(paragraph, xml: str):
    """Substitui as propriedades do parágrafo. `xml` é o conteúdo de <w:pPr>, na ordem do schema."""
    p = paragraph._p
    if p.pPr is not None:
        p.remove(p.pPr)
    p.insert(0, parse_xml(f'<w:pPr {nsdecls("w")}>{xml}</w:pPr>'))
    return paragraph


def _run(paragraph, texto: str, rpr: str = ""):
    """Adiciona um run com as propriedades `rpr` (conteúdo de <w:rPr>, na ordem do schema)."""
    run = paragraph.add_run(texto)
    if rpr:
        run._r.insert(0, parse_xml(f'<w:rPr {nsdecls("w")}>{rpr}</w:rPr>'))
    return run


def _break(paragraph, rpr: str = ""):
    run = _run(paragraph, "", rpr)
    run.add_break()


def _tabela(doc, linhas: int, grid: list[int], largura: int, recuo: int = 0):
    """Tabela "Table Grid" (estilo do papel timbrado) com colunas em twips e layout fixo."""
    table = doc.add_table(rows=linhas, cols=len(grid))
    tbl = table._tbl
    tbl.remove(tbl.tblPr)
    recuo_xml = f'<w:tblInd w:w="{recuo}" w:type="dxa"/>' if recuo else ""
    tbl.insert(0, parse_xml(
        f'<w:tblPr {nsdecls("w")}><w:tblStyle w:val="Tabelacomgrade"/>'
        f'<w:tblW w:w="{largura}" w:type="dxa"/>{recuo_xml}<w:tblLayout w:type="fixed"/>'
        '<w:tblLook w:val="04A0" w:firstRow="1" w:lastRow="0" w:firstColumn="1" w:lastColumn="0" '
        'w:noHBand="0" w:noVBand="1"/></w:tblPr>'
    ))
    for gc, w in zip(tbl.tblGrid.findall(qn("w:gridCol")), grid):
        gc.set(qn("w:w"), str(w))
    for row in table.rows:
        for cell, w in zip(row.cells, grid):
            cell.width = Twips(w)
    return table


def _linha(table, idx: int, altura: int | None = None):
    """Linha que não quebra entre páginas, com altura mínima em twips."""
    trPr = table.rows[idx]._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:cantSplit"))
    if altura:
        h = OxmlElement("w:trHeight")
        h.set(qn("w:val"), str(altura))
        h.set(qn("w:hRule"), "atLeast")
        trPr.append(h)


def _mesclar_linha(table, idx: int, largura: int):
    row = table.rows[idx]
    cell = row.cells[0].merge(row.cells[-1])
    cell.width = Twips(largura)
    return cell


def _celula_foto(cell, foto: Foto, max_largura: int, max_altura: int, ppr: str):
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    para = _ppr(cell.paragraphs[0], ppr)
    _add_picture_contida(para.add_run(), foto.conteudo, max_largura, max_altura)


def _descricao(doc, texto: str, ppr: str, rpr: str):
    """Cada bloco separado por linha em branco vira um parágrafo."""
    for bloco in texto.strip().split("\n\n"):
        bloco = bloco.strip()
        if bloco:
            _run(_ppr(doc.add_paragraph(), ppr), bloco, rpr)


def _doc_do_papel_timbrado(modelo: ModeloRelatorio):
    caminho = os.path.join(TEMPLATES_DIR, modelo.papel_timbrado)
    if not modelo.papel_timbrado or not os.path.exists(caminho):
        raise RuntimeError(f"Papel timbrado do modelo {modelo.nome} não encontrado: {modelo.papel_timbrado}")
    return Document(caminho)


# ═══════════════════════════════ Layout Buonny ═══════════════════════════════
# Mapeado de "JRM6D65 Buonny 24_10_2025.docx": A4, margens 2,99/2,5/3,0/3,0 cm, Calibri (tema).
# Fotos em pares numa tabela de 9783 twips (17,26 cm) recuada 644 twips à esquerda, legenda
# "Anexos 1 e 2 – ..." na linha de baixo.

_BY_CALIBRI = '<w:rFonts w:asciiTheme="minorHAnsi" w:hAnsiTheme="minorHAnsi" w:cstheme="minorHAnsi"/>'
_BY_TEXTO = f'{_BY_CALIBRI}<w:color w:val="333333"/>'
_BY_TABELA = 9783
_BY_GRID = [4891, 4892]
_BY_FOTO_MAX_ALTURA = Cm(8.55)
_BY_FOTO_MAX_LARGURA = Cm(8.1)        # célula de 8,63 cm menos margens internas e uma folga
_BY_FOTO_UNICA_MAX_LARGURA = Cm(16.6)


def _buonny_campos(doc, secao, dados: dict):
    """Campos da seção num parágrafo Normal (Web), um por linha; `paragrafo_proprio` abre outro."""
    para = None
    for campo in secao.campos:
        if para is None or campo.paragrafo_proprio:
            para = _ppr(doc.add_paragraph(),
                        '<w:pStyle w:val="NormalWeb"/>'
                        '<w:spacing w:before="0" w:beforeAutospacing="0" w:after="150" w:afterAutospacing="0"/>')
        else:
            _break(para, _BY_TEXTO)
        _run(para, campo.rotulo, f'<w:rStyle w:val="Forte"/>{_BY_TEXTO}')
        valor = str(dados.get(campo.chave) or "").strip()
        _run(para, f": {valor}" if valor else ":", _BY_TEXTO)


def _buonny_grupo_fotos(doc, fotos: list[Foto], primeiro: int):
    par = len(fotos) == 2
    table = _tabela(doc, 2, _BY_GRID, _BY_TABELA, recuo=-644)
    _linha(table, 0)
    _linha(table, 1, 568)
    ppr_foto = ('<w:keepNext/><w:spacing w:before="57" w:after="57" w:line="240" w:lineRule="auto"/>'
                '<w:jc w:val="center"/>')

    if par:
        for col, foto in enumerate(fotos):
            _celula_foto(table.cell(0, col), foto, _BY_FOTO_MAX_LARGURA, _BY_FOTO_MAX_ALTURA, ppr_foto)
        rotulo = f"Anexos {primeiro} e {primeiro + 1}"
    else:
        cell = _mesclar_linha(table, 0, _BY_TABELA)
        _celula_foto(cell, fotos[0], _BY_FOTO_UNICA_MAX_LARGURA, _BY_FOTO_MAX_ALTURA, ppr_foto)
        rotulo = f"Anexo {primeiro}"

    cell = _mesclar_linha(table, 1, _BY_TABELA)
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    para = _ppr(cell.paragraphs[0], '<w:pStyle w:val="NormalWeb"/><w:jc w:val="center"/>')
    _run(para, rotulo, f'{_BY_CALIBRI}<w:b/><w:bCs/>')
    legenda = _legenda_grupo(fotos)
    if legenda:
        _run(para, f" – {legenda}", _BY_CALIBRI)


def _gerar_buonny(modelo: ModeloRelatorio, dados: dict, descricao: str, fotos: list[Foto]):
    doc = _doc_do_papel_timbrado(modelo)

    # Página 1: dados da ficha
    for secao in modelo.secoes:
        titulo = _ppr(doc.add_paragraph(),
                      '<w:pStyle w:val="Ttulo2"/>'
                      '<w:spacing w:before="300" w:beforeAutospacing="0" w:after="150" w:afterAutospacing="0"/>')
        _run(titulo, secao.titulo, f'{_BY_TEXTO}<w:sz w:val="28"/><w:szCs w:val="28"/>')
        _buonny_campos(doc, secao, dados)

    # Página 2: descrição da ocorrência
    titulo = _ppr(doc.add_paragraph(),
                  '<w:pStyle w:val="NormalWeb"/><w:pageBreakBefore/>'
                  '<w:spacing w:before="0" w:beforeAutospacing="0" w:after="240" w:afterAutospacing="0"/>'
                  '<w:jc w:val="center"/>')
    _run(titulo, modelo.titulo_descricao,
         '<w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/><w:b/><w:sz w:val="28"/><w:szCs w:val="28"/>')
    _ppr(doc.add_paragraph(), '<w:spacing w:line="360" w:lineRule="auto"/><w:jc w:val="both"/>')
    _descricao(doc, descricao, '<w:pStyle w:val="NormalWeb"/>', _BY_CALIBRI)

    # Páginas 3+: registros fotográficos, em pares (a última sozinha, se sobrar)
    if fotos:
        titulo = _ppr(doc.add_paragraph(),
                      '<w:pageBreakBefore/><w:spacing w:line="360" w:lineRule="auto"/><w:jc w:val="center"/>')
        _run(titulo, modelo.titulo_fotos, '<w:rFonts w:cstheme="minorHAnsi"/><w:b/><w:sz w:val="28"/><w:szCs w:val="28"/>')
        _ppr(doc.add_paragraph(), '<w:spacing w:line="360" w:lineRule="auto"/>')
        for i in range(0, len(fotos), 2):
            _buonny_grupo_fotos(doc, fotos[i:i + 2], i + 1)
            doc.add_paragraph()  # espaço entre as tabelas

    return doc


# ══════════════════════════════ Layout Opentech ══════════════════════════════
# Mapeado de "HUM6I26 opentech 13_10_2025.docx": A4, margens 3,14/0,98/3,12/2,80 cm, papel
# timbrado de página inteira atrás do texto, Calibri 12 (tema). Uma tabela de 9746 twips por
# página: foto (ou par de fotos, uma em cada linha) + "Fotografia NN:" | legenda.

_OT_TITULO = '<w:rFonts w:asciiTheme="majorHAnsi" w:hAnsiTheme="majorHAnsi" w:cstheme="majorHAnsi"/><w:b/><w:bCs/><w:sz w:val="28"/><w:szCs w:val="28"/>'
_OT_ROTULO = '<w:b/><w:bCs/><w:sz w:val="20"/><w:szCs w:val="20"/>'
_OT_10PT = '<w:sz w:val="20"/><w:szCs w:val="20"/>'
_OT_TABELA = 9746
_OT_GRID_UNICA = [1555, 8191]
_OT_GRID_PAR = [1838, 7908]
_OT_FOTO_MAX_LARGURA = Cm(16.6)


def _opentech_titulo_secao(doc, texto: str):
    _run(_ppr(doc.add_paragraph(), f'<w:outlineLvl w:val="1"/><w:rPr>{_OT_TITULO}</w:rPr>'), texto, _OT_TITULO)
    _ppr(doc.add_paragraph(), f'<w:outlineLvl w:val="1"/><w:rPr>{_OT_TITULO}</w:rPr>')


def _opentech_campos(doc, secao, dados: dict):
    """Um campo por parágrafo: rótulo e ":" em negrito 10 pt, valor em 12 pt."""
    for campo in secao.campos:
        para = doc.add_paragraph()
        valor = str(dados.get(campo.chave) or "").strip()
        if campo.rotulo_simples:
            _run(para, f"{campo.rotulo}: {valor}".rstrip())
            continue
        _run(para, campo.rotulo, _OT_ROTULO)
        _run(para, ":", _OT_10PT)
        if valor:
            _run(para, f" {valor}")
    doc.add_paragraph()


def _opentech_grupo_fotos(doc, fotos: list[Foto], primeiro: int):
    par = len(fotos) == 2
    ppr_foto = '<w:keepNext/><w:spacing w:line="240" w:lineRule="auto"/><w:jc w:val="center"/>'
    ppr_texto = '<w:spacing w:line="360" w:lineRule="auto"/>'

    if par:
        # Linhas de 9,98 cm e 10,47 cm, como no original
        table = _tabela(doc, 3, _OT_GRID_PAR, _OT_TABELA)
        for idx, (altura, foto) in enumerate(zip((5655, 5934), fotos)):
            _linha(table, idx, altura)
            cell = _mesclar_linha(table, idx, _OT_TABELA)
            _celula_foto(cell, foto, _OT_FOTO_MAX_LARGURA, Twips(altura - 340), ppr_foto)
        rotulo = f"Fotografia {primeiro:02d} e {primeiro + 1:02d}:"
    else:
        table = _tabela(doc, 2, _OT_GRID_UNICA, _OT_TABELA)
        _linha(table, 0, 6222)
        cell = _mesclar_linha(table, 0, _OT_TABELA)
        _celula_foto(cell, fotos[0], _OT_FOTO_MAX_LARGURA, Twips(6222 - 340), ppr_foto)
        rotulo = f"Fotografia {primeiro:02d}:"

    ultima = len(table.rows) - 1
    _linha(table, ultima)
    _run(_ppr(table.cell(ultima, 0).paragraphs[0], ppr_texto), rotulo,
         f'<w:rFonts w:cs="Hind"/>{_OT_ROTULO}')
    legenda = _legenda_grupo(fotos)
    if legenda:
        _run(_ppr(table.cell(ultima, 1).paragraphs[0], ppr_texto), legenda,
             '<w:rFonts w:ascii="Hind" w:hAnsi="Hind" w:cs="Hind"/><w:sz w:val="22"/><w:szCs w:val="22"/>')


def _gerar_opentech(modelo: ModeloRelatorio, dados: dict, descricao: str, fotos: list[Foto]):
    doc = _doc_do_papel_timbrado(modelo)

    # Página 1: dados da ficha
    for secao in modelo.secoes:
        _opentech_titulo_secao(doc, secao.titulo)
        _opentech_campos(doc, secao, dados)

    # Página 2: descrição da ocorrência
    titulo = _ppr(doc.add_paragraph(),
                  '<w:pageBreakBefore/><w:spacing w:line="360" w:lineRule="auto"/><w:jc w:val="center"/>')
    _run(titulo, modelo.titulo_descricao, _OT_TITULO)
    _ppr(doc.add_paragraph(), '<w:spacing w:line="360" w:lineRule="auto"/>')
    _descricao(doc, descricao,
               '<w:spacing w:before="100" w:beforeAutospacing="1" w:after="100" w:afterAutospacing="1"/>', "")

    # Páginas 3+: uma tabela por página. Com quantidade ímpar, a primeira foto vai sozinha
    # (como no original: "Fotografia 01", depois "02 e 03", "04 e 05"...).
    if fotos:
        titulo = _ppr(doc.add_paragraph(), '<w:pageBreakBefore/><w:jc w:val="center"/>')
        _run(titulo, modelo.titulo_fotos, _OT_TITULO)
        _ppr(doc.add_paragraph(), '<w:jc w:val="center"/>')

        grupos = [fotos[:1]] if len(fotos) % 2 else []
        grupos += [fotos[i:i + 2] for i in range(len(fotos) % 2, len(fotos), 2)]
        numero = 1
        for idx, grupo in enumerate(grupos):
            if idx:
                _ppr(doc.add_paragraph(), '<w:spacing w:line="360" w:lineRule="auto"/>').add_run().add_break(WD_BREAK.PAGE)
            _opentech_grupo_fotos(doc, grupo, numero)
            numero += len(grupo)
        _ppr(doc.add_paragraph(), '<w:spacing w:line="360" w:lineRule="auto"/>')

    return doc


# ═════════════════════════════════ Layout BRK ═════════════════════════════════
# Porte do gerador BRK original: documento montado do zero.

_COR_TEXTO = (0x33, 0x33, 0x33)
_COR_LEGENDA = (0xFF, 0xFF, 0xFF)
_FUNDO_LEGENDA = "262626"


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
            legenda = _legenda_grupo(fotos[i:i + 2])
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


def _gerar_brk(modelo: ModeloRelatorio, dados: dict, descricao: str, fotos: list[Foto]):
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

    return doc


# ═══════════════════════════════════════════════════════════════════════════

_LAYOUTS = {
    "brk": _gerar_brk,
    "buonny": _gerar_buonny,
    "opentech": _gerar_opentech,
}


def gerar_docx(modelo: ModeloRelatorio, dados: dict, descricao: str, fotos: list[Foto]) -> bytes:
    gerar = _LAYOUTS.get(modelo.layout)
    if not gerar:
        raise RuntimeError(f"Layout de documento desconhecido: {modelo.layout}")
    doc = gerar(modelo, dados, descricao, fotos)
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
