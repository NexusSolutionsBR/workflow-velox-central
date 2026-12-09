"""
Parser do texto da ficha colado pelo operador ("Rótulo: valor").

Os rótulos aceitos vêm do modelo (`Campo.rotulos_aceitos`). A comparação ignora
acentos, caixa e espaços extras, e funciona tanto com um campo por linha quanto
com vários campos na mesma linha ("Cliente: X CNPJ: Y").
"""

import re
import unicodedata

from app.services.gerador.modelos import ModeloRelatorio


def _fold_char(c: str) -> str:
    """Um caractere sem acento e em minúsculo — sempre UM caractere, para que as
    posições no texto normalizado continuem valendo no texto original."""
    base = "".join(ch for ch in unicodedata.normalize("NFKD", c) if not unicodedata.combining(ch))
    return (base[:1] or c).lower()


def _fold(texto: str) -> str:
    return "".join(_fold_char(c) for c in texto)


def _label_pattern(rotulo: str) -> str:
    partes = _fold(rotulo).split()
    return r"\s+".join(re.escape(p) for p in partes)


def _remove_titulos_secao(texto: str) -> str:
    linhas = []
    for linha in texto.splitlines():
        limpa = linha.strip()
        if not limpa:
            continue
        # "Dados do Veículo", "Dados da Ocorrência"... são títulos, não campos
        if _fold(limpa).startswith(("dados do", "dados da")) and ":" not in limpa:
            continue
        linhas.append(limpa)
    return "\n".join(linhas)


def parse_texto_ficha(texto_bruto: str, modelo: ModeloRelatorio) -> dict[str, str]:
    """Devolve {chave: valor} para TODOS os campos do modelo (vazio quando não encontrado)."""
    texto = _remove_titulos_secao(texto_bruto or "")
    texto_fold = _fold(texto)

    rotulo_para_chave: dict[str, str] = {}
    for campo in modelo.campos:
        for rotulo in campo.rotulos_aceitos:
            rotulo_para_chave.setdefault(_label_pattern(rotulo), campo.chave)

    # Rótulos mais longos primeiro: "placa do cavalo" antes de "placa", etc.
    padroes = sorted(rotulo_para_chave, key=len, reverse=True)
    regex = re.compile(r"(?<!\w)(" + "|".join(f"(?:{p})" for p in padroes) + r")\s*:")

    ocorrencias = []  # (inicio_rotulo, fim_dois_pontos, chave)
    for m in regex.finditer(texto_fold):
        rotulo_achado = m.group(1)
        chave = next(
            (ch for p, ch in rotulo_para_chave.items() if re.fullmatch(p, rotulo_achado)),
            None,
        )
        if chave:
            ocorrencias.append((m.start(), m.end(), chave))

    resultado = {c.chave: "" for c in modelo.campos}
    preenchidos: set[str] = set()
    for i, (_, fim, chave) in enumerate(ocorrencias):
        if chave in preenchidos:  # vale a primeira ocorrência do rótulo
            continue
        prox_inicio = ocorrencias[i + 1][0] if i + 1 < len(ocorrencias) else len(texto)
        trecho = texto[fim:prox_inicio].strip()
        # O valor fica na mesma linha do rótulo (ou na linha seguinte, se o rótulo terminou a linha)
        valor = trecho.split("\n", 1)[0].strip() if trecho else ""
        resultado[chave] = valor
        preenchidos.add(chave)

    return resultado
