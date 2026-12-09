"""
Agente do Gerador de Relatórios.

Transforma as ocorrências da ficha no Center em texto corrido (descrição da
ocorrência). As instruções vêm do modelo do relatório (`ModeloRelatorio.prompt_ia`),
para que cada cliente tenha o seu estilo de redação.
"""

import re

from agno.agent import Agent

from app.agents.llm_factory import get_model, is_ai_configured
from app.services.gerador.modelos import ModeloRelatorio


def _contexto_ficha(modelo: ModeloRelatorio, dados: dict) -> str:
    partes = []
    for rotulo, chaves in modelo.contexto_ia:
        valores = [str(dados.get(ch) or "").strip() for ch in chaves]
        if valores and valores[0]:
            partes.append(f"{rotulo}: {'/'.join(v for v in valores if v)}")
    return ("DADOS DA FICHA:\n" + "\n".join(partes) + "\n\n") if partes else ""


def _limpar_texto(texto: str) -> str:
    """Remove formatação markdown que o modelo às vezes escreve e normaliza parágrafos."""
    texto = re.sub(r"[*#`]+", "", texto)
    paragrafos = [" ".join(p.split()) for p in re.split(r"\n\s*\n", texto)]
    return "\n\n".join(p for p in paragrafos if p)


def gerar_descricao(modelo: ModeloRelatorio, ocorrencias_texto: str, dados: dict) -> str:
    """Gera a descrição em texto corrido. Falha do provider levanta exceção
    (nunca devolver a mensagem de erro como se fosse o texto do relatório)."""
    if not is_ai_configured():
        return (
            "[TEXTO SIMULADO — NENHUMA CHAVE DE IA CONFIGURADA]\n\n"
            "Configure AI_PROVIDER e a chave correspondente no .env para ativar a geração real.\n\n"
            f"Ocorrências encontradas:\n{ocorrencias_texto[:1500]}"
        )

    agent = Agent(
        name=f"GeradorRelatorio-{modelo.id}",
        model=get_model(),
        instructions=[modelo.prompt_ia],
        markdown=False,
    )
    resposta = agent.run(
        f"{_contexto_ficha(modelo, dados)}OCORRÊNCIAS (em ordem cronológica):\n\n{ocorrencias_texto}\n\n"
        "Gere um relatório em texto corrido profissional descrevendo as ações importantes."
    )
    conteudo = str(resposta.content or "")

    # O Agno não levanta exceção quando o provider falha: devolve o erro como conteúdo.
    status = getattr(resposta, "status", None)
    if getattr(status, "value", status) == "ERROR":
        raise RuntimeError(f"Falha na geração do texto: {conteudo or 'erro sem mensagem'}")

    texto = _limpar_texto(conteudo)
    if not texto:
        raise RuntimeError("Falha na geração do texto: resposta vazia")
    return texto
