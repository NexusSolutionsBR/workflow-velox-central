"""
Modelos do Gerador de Relatórios.

Cada modelo descreve, num só lugar, tudo o que varia entre os relatórios de clientes:
seções e campos da ficha (com os rótulos aceitos no texto colado pelo operador),
logo e rodapé do documento, instruções da IA e quais campos vão de contexto para ela.

Para criar um novo modelo: definir um `ModeloRelatorio` e registrá-lo em `MODELOS`.
O parser, a IA, o DOCX e a tela do frontend se adaptam sozinhos. Um cliente com
diagramação nova precisa ainda de um layout em documento.py e do papel timbrado.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Campo:
    chave: str
    rotulo: str
    # Rótulos aceitos no texto colado, além do próprio rótulo (acento e caixa são ignorados)
    sinonimos: tuple[str, ...] = ()
    # Layout Buonny: o campo abre um parágrafo próprio (os demais da seção vão no mesmo, com quebra de linha)
    paragrafo_proprio: bool = False
    # Layout Opentech: "Rótulo: valor" inteiro em texto normal, sem o rótulo em negrito
    rotulo_simples: bool = False

    @property
    def rotulos_aceitos(self) -> tuple[str, ...]:
        return (self.rotulo, *self.sinonimos)


@dataclass(frozen=True)
class Secao:
    titulo: str
    campos: tuple[Campo, ...]


@dataclass(frozen=True)
class ModeloRelatorio:
    id: str
    nome: str
    descricao: str
    secoes: tuple[Secao, ...]
    prompt_ia: str
    # Diagramação do DOCX (services/gerador/documento.py): "brk", "buonny" ou "opentech"
    layout: str = "brk"
    # Layout "brk": logo do cabeçalho e rodapé desenhados pelo código (arquivos em app/templates/gerador/)
    logo: str = ""
    rodape: str = ""             # linhas separadas por \n
    # Demais layouts: DOCX sem corpo tirado do relatório oficial do cliente (cabeçalho, rodapé,
    # margens, estilos e tema), em app/templates/gerador/. O código só escreve o corpo.
    papel_timbrado: str = ""
    # (rótulo enviado à IA, chaves cujos valores são unidos por "/")
    contexto_ia: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # Pré-preenchimento pela ficha no Center: (chave do campo, campo do Center, formato)
    # formato: "" (texto), "uf" (código IBGE → sigla), "hora" (data ISO → HH:MM)
    campos_center: tuple[tuple[str, str, str], ...] = ()
    # Campo usado no nome do arquivo gerado (cai para o nº da ficha se vazio)
    campo_nome_arquivo: str = ""
    titulo_descricao: str = "Descrição da ocorrência"
    titulo_fotos: str = "Registros Fotográficos"
    exemplo_texto: str = field(default="")

    @property
    def campos(self) -> list[Campo]:
        return [c for s in self.secoes for c in s.campos]

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "nome": self.nome,
            "descricao": self.descricao,
            "exemploTexto": self.exemplo_texto,
            "secoes": [
                {"titulo": s.titulo, "campos": [{"chave": c.chave, "rotulo": c.rotulo} for c in s.campos]}
                for s in self.secoes
            ],
        }


# ═══════════════════════════════ Modelo BRK ═══════════════════════════════

_BRK_PROMPT = """Você é um redator profissional de relatórios de monitoramento de veículos e cargas.
Sua tarefa é transformar um conjunto de ocorrências cronológicas em um texto corrido, formal e profissional.

Regras:
1. Escreva em TEXTO CORRIDO, sem bullets, sem listas, sem tópicos.
2. Use linguagem formal e profissional.
3. Comece sempre com: "Na data de DD/MM/AAAA, nossa central de monitoramento recebeu a solicitação de [MOTIVO] do veículo de placa [PLACA], conduzido pelo Sr. [NOME DO MOTORISTA]."
4. Use "Mediante o exposto" para conectar a primeira frase com as ações tomadas.
5. Descreva APENAS as ações importantes e relevantes em ordem cronológica.
6. Quando mencionar informações de pessoas, use "Sr." ou "Sra." antes do nome.
7. Use expressões como: "o agente informa que", "em continuidade", "posteriormente", "em seguida".
8. IGNORE ocorrências internas de sistema como avanço de situação.
9. Separe o texto em parágrafos quando mudar o contexto significativamente (ex: chegada ao local, procedimentos, finalização). Separe os parágrafos com uma linha em branco.
10. No final, descreva a finalização do atendimento se houver.
11. NÃO invente informações que não estão nas ocorrências.
12. Use o padrão brasileiro de data: DD/MM/AAAA.
13. Não use formatação markdown (asteriscos, negrito, títulos).
"""

MODELO_BRK = ModeloRelatorio(
    id="brk",
    nome="BRK",
    descricao="Relatório de ocorrência BRK — dados da ficha, descrição e registros fotográficos.",
    layout="brk",
    logo="logo_brk.png",
    rodape=(
        "R WERNER VON SIEMENS, 111 – Lapa de baixo- São Paulo – SP – CEP: 05.069-900\n"
        "Fone: (11) 3028-1600 – Fax: (11) 3028-1618"
    ),
    prompt_ia=_BRK_PROMPT,
    contexto_ia=(
        ("Placa do veículo", ("placa_cavalo",)),
        ("Motorista", ("motorista_nome",)),
        ("Motivo do acionamento", ("motivo_acionamento",)),
        ("Local", ("cidade", "estado")),
        ("Cliente", ("cliente",)),
    ),
    campo_nome_arquivo="placa_cavalo",
    # O Center só tem estes campos; motorista, transportadora, carga, iscas etc. vêm do texto colado.
    # ("cliente" do Center é a contratante da Velox, não o cliente do relatório BRK.)
    campos_center=(
        ("placa_cavalo", "placa_veiculo", ""),
        ("modelo", "modelo_veiculo", ""),
        ("cidade", "cidade_ocorrencia", ""),
        ("estado", "estado_ocorrencia", "uf"),
        ("ponto_referencia", "coordenadas_ocorrencia", ""),
        ("hora_acionamento", "data_acionamento", "hora"),
    ),
    exemplo_texto="Dados do Cliente/Viagem\nCliente: LOSUNG...\nCNPJ: 31.701...",
    secoes=(
        Secao("Dados do Cliente/Viagem", (
            Campo("cliente", "Cliente"),
            Campo("cnpj", "CNPJ"),
            Campo("transportadora", "Transportadora"),
            Campo("origem", "Origem"),
            Campo("destino", "Destino"),
            Campo("carga", "Carga/Mercadoria", ("Carga", "Mercadoria")),
            Campo("valor_mercadoria", "Valor da mercadoria", ("Valor mercadoria",)),
            Campo("autorizacao_embarque", "Autorização de embarque", ("Autorização embarque",)),
        )),
        Secao("Dados do Veículo", (
            Campo("placa_cavalo", "Placa do cavalo", ("Placa cavalo",)),
            Campo("marca_cavalo", "Marca do cavalo", ("Marca cavalo",)),
            Campo("modelo", "Modelo"),
            Campo("cor", "Cor"),
            Campo("placa_carreta", "Placa Carreta", ("Placa da carreta",)),
            Campo("tipo_carroceria", "Tipo Carroceria", ("Tipo de carroceria",)),
            Campo("tecnologia_veiculo", "Tecnologia do Veículo", ("Tecnologia veículo",)),
            Campo("numero_equipamento", "Número do Equipamento"),
            Campo("tecnologia_isca", "Tecnologia 2º Rastreador/Isca",
                  ("Tecnologia 2 Rastreador/Isca", "Tecnologia 2º Rastreador")),
            Campo("numero_isca", "Número do 2º Rastreador/Isca", ("Número do 2 Rastreador/Isca",)),
        )),
        Secao("Dados do Motorista", (
            Campo("motorista_nome", "Nome"),
            Campo("motorista_cpf", "CPF"),
            Campo("motorista_telefone", "Telefone"),
        )),
        Secao("Dados da Ocorrência", (
            Campo("cidade", "Cidade"),
            Campo("estado", "Estado"),
            Campo("ponto_referencia", "Ponto de Referência"),
            Campo("data_ultima_posicao", "Data última Posição"),
        )),
        Secao("Dados do Acionamento", (
            Campo("motivo_acionamento", "Motivo do acionamento", ("Motivo acionamento",)),
            Campo("hora_acionamento", "Hora do acionamento", ("Hora acionamento",)),
        )),
    ),
)


# Campos comuns aos relatórios Buonny e Opentech (mesma ficha de origem; os rótulos
# seguem o texto dos relatórios oficiais de cada cliente)
_CAMPOS_VIAGEM = (
    Campo("cliente", "Cliente"),
    Campo("cnpj", "CNPJ"),
    Campo("transportadora", "Transportadora"),
    Campo("origem", "Origem"),
    Campo("destino", "Destino"),
    Campo("carga", "Carga/Mercadoria", ("Carga", "Mercadoria")),
    Campo("valor_mercadoria", "Valor da mercadoria", ("Valor mercadoria",)),
    Campo("autorizacao_embarque", "Autorização de embarque", ("Autorização embarque",)),
)
_CAMPOS_MOTORISTA = (
    Campo("motorista_nome", "Nome"),
    Campo("motorista_cpf", "CPF"),
    Campo("motorista_telefone", "Telefone"),
)


def _campos_veiculo(com_acento: bool) -> tuple[Campo, ...]:
    veiculo, numero = ("Veículo", "Número") if com_acento else ("Veiculo", "Numero")
    return (
        Campo("placa_cavalo", "Placa do cavalo", ("Placa cavalo",)),
        Campo("marca_cavalo", "Marca do cavalo", ("Marca cavalo",)),
        Campo("modelo", "Modelo"),
        Campo("cor", "Cor"),
        Campo("placa_carreta", "Placa Carreta", ("Placa da carreta",)),
        Campo("tipo_carroceria", "Tipo Carroceria", ("Tipo de carroceria",)),
        Campo("tecnologia_veiculo", f"Tecnologia do {veiculo}", ("Tecnologia veículo",)),
        Campo("numero_equipamento", f"{numero} do Equipamento"),
        Campo("tecnologia_isca", "Tecnologia 2º Rastreador/Isca",
              ("Tecnologia 2 Rastreador/Isca", "Tecnologia 2º Rastreador")),
        Campo("numero_isca", f"{numero} do 2º Rastreador/Isca", ("Número do 2 Rastreador/Isca",)),
    )


_CONTEXTO_IA_PADRAO = (
    ("Placa do veículo", ("placa_cavalo",)),
    ("Motorista", ("motorista_nome",)),
    ("Motivo do acionamento", ("motivo_acionamento",)),
    ("Local", ("cidade", "estado")),
    ("Cliente", ("cliente",)),
)

# ═══════════════════════════════ Modelo Buonny ═══════════════════════════════

_BUONNY_PROMPT = """Você é um redator profissional de relatórios de pronta resposta para a gerenciadora de risco Buonny.
Sua tarefa é transformar um conjunto de ocorrências cronológicas em um texto corrido, formal e profissional.

Regras:
1. Escreva em TEXTO CORRIDO, sem bullets, sem listas, sem tópicos.
2. Use linguagem formal e profissional.
3. Comece sempre com: "Na data de DD/MM/AAAA, nossa central de monitoramento recebeu a solicitação de [MOTIVO] para o veículo de placa [PLACA], conduzido pelo Sr. [NOME DO MOTORISTA]."
4. Na mesma frase de abertura, continue com "Mediante ao exposto, imediatamente foi encaminhado um agente para o seguinte endereço: [ENDEREÇO]." quando o endereço constar nas ocorrências.
5. Refira-se ao prestador sempre como "o agente". Use expressões como: "o agente chegou ao local solicitado e informou que", "em continuidade", "posteriormente", "em seguida".
6. Descreva APENAS as ações importantes e relevantes em ordem cronológica.
7. Quando mencionar informações de pessoas, use "Sr." ou "Sra." antes do nome.
8. IGNORE ocorrências internas de sistema como avanço de situação.
9. Separe o texto em parágrafos curtos quando mudar o contexto (abertura, chegada ao local, situação encontrada, finalização). Separe os parágrafos com uma linha em branco.
10. Na finalização, se houver quem autorizou, escreva: "Após a realização de todos os procedimentos solicitados, o Sr. [NOME] (Buonny) autorizou a finalização do atendimento."
11. Se houver registros fotográficos, termine com: "O agente encerrou o serviço e disponibilizou registros fotográficos como comprovação da ocorrência."
12. NÃO invente informações que não estão nas ocorrências.
13. Use o padrão brasileiro de data: DD/MM/AAAA.
14. Não use formatação markdown (asteriscos, negrito, títulos).
"""

MODELO_BUONNY = ModeloRelatorio(
    id="buonny",
    nome="Buonny",
    descricao="Relatório de ocorrência Buonny — dados da ficha, descrição e registros fotográficos em pares.",
    layout="buonny",
    papel_timbrado="papel_buonny.docx",
    prompt_ia=_BUONNY_PROMPT,
    contexto_ia=_CONTEXTO_IA_PADRAO,
    campo_nome_arquivo="placa_cavalo",
    campos_center=MODELO_BRK.campos_center,
    titulo_descricao="Descrição da Ocorrência",
    exemplo_texto="Dados do Cliente/Viagem\nCliente: GFL LOGISTICA...\nCNPJ: 23820...",
    secoes=(
        Secao("Dados do Cliente/Viagem", _CAMPOS_VIAGEM),
        Secao("Dados do Veículo", _campos_veiculo(com_acento=False)),
        Secao("Dados do Motorista", _CAMPOS_MOTORISTA),
        Secao("Dados da Ocorrência", (
            Campo("cidade", "Cidade"),
            Campo("estado", "Estado"),
            Campo("ponto_referencia", "Ponto de Referência"),
            Campo("data_ultima_posicao", "Data Última Posição"),
        )),
        Secao("Dados do Acionamento", (
            Campo("motivo_acionamento", "Motivo do acionamento", ("Motivo acionamento",)),
            Campo("aprovado_por", "Aprovado por", paragrafo_proprio=True),
        )),
    ),
)

# ══════════════════════════════ Modelo Opentech ══════════════════════════════

_OPENTECH_PROMPT = """Você é um redator profissional de relatórios de pronta resposta para a gerenciadora de risco Opentech.
Sua tarefa é transformar um conjunto de ocorrências cronológicas em um texto corrido, formal e profissional.

Regras:
1. Escreva em TEXTO CORRIDO, sem bullets, sem listas, sem tópicos.
2. Use linguagem formal e profissional.
3. Comece sempre com: "A base de apoio ao sinistro (BAS) solicitou deslocamento do apoio devido [MOTIVO] do veículo de placa [PLACA] até a cidade de [CIDADE]/[UF]."
4. Refira-se ao prestador sempre como "o agente de campo". Ex.: "O agente de campo deslocou-se de sua base em direção à cidade de [CIDADE] – [UF]." e "Ao chegar ao local, o agente de campo informou sua presença e iniciou as buscas."
5. Descreva APENAS as ações importantes e relevantes em ordem cronológica: deslocamento, chegada, localização do veículo, situação do condutor e da carga, conferências realizadas.
6. Quando mencionar informações de pessoas, use "Sr." ou "Sra." antes do nome.
7. IGNORE ocorrências internas de sistema como avanço de situação.
8. Escreva um parágrafo curto para cada etapa do atendimento. Separe os parágrafos com uma linha em branco.
9. Se houve preservação do veículo sem intercorrências, escreva: "Durante todo o atendimento, a preservação transcorreu sem alterações."
10. Na finalização, se houver quem autorizou, escreva: "O Sr. [NOME] (Opentech GR) foi informado da situação e solicitou a finalização do atendimento."
11. NÃO invente informações que não estão nas ocorrências.
12. Use o padrão brasileiro de data: DD/MM/AAAA.
13. Não use formatação markdown (asteriscos, negrito, títulos).
"""

MODELO_OPENTECH = ModeloRelatorio(
    id="opentech",
    nome="Opentech",
    descricao="Relatório de ocorrência Opentech — dados da ficha, descrição e fotografias numeradas.",
    layout="opentech",
    papel_timbrado="papel_opentech.docx",
    prompt_ia=_OPENTECH_PROMPT,
    contexto_ia=_CONTEXTO_IA_PADRAO,
    campo_nome_arquivo="placa_cavalo",
    # Sem as coordenadas no Ponto de Referência: no relatório Opentech elas vão em Latitude/Longitude
    campos_center=tuple(c for c in MODELO_BRK.campos_center if c[0] != "ponto_referencia"),
    titulo_descricao="DESCRIÇÃO DA OCORRÊNCIA",
    titulo_fotos="REGISTROS FOTOGRÁFICOS",
    exemplo_texto="Dados do Cliente/Viagem\nCliente: MOVECTA S.A....\nCNPJ: 58317...",
    secoes=(
        Secao("Dados do Cliente/Viagem", _CAMPOS_VIAGEM),
        Secao("Dados do Veículo", _campos_veiculo(com_acento=True)),
        Secao("Dados do Motorista", _CAMPOS_MOTORISTA),
        Secao("Dados da Ocorrência", (
            Campo("cidade", "Cidade"),
            Campo("estado", "Estado"),
            Campo("ponto_referencia", "Ponto de Referência"),
            Campo("data_ultima_posicao", "Data Última Posição"),
            Campo("latitude", "Latitude"),
            Campo("longitude", "Longitude"),
        )),
        Secao("Dados do Acionamento", (
            Campo("motivo_acionamento", "Motivo do acionamento", ("Motivo acionamento",)),
            Campo("autorizado_por", "Autorizado por (1-Cliente 2-OpenTech)",
                  ("Autorizado por",), rotulo_simples=True),
        )),
    ),
)


# Ordem de registro = ordem exibida na tela
MODELOS: dict[str, ModeloRelatorio] = {m.id: m for m in (MODELO_BRK, MODELO_BUONNY, MODELO_OPENTECH)}


def get_modelo(modelo_id: str) -> ModeloRelatorio | None:
    return MODELOS.get((modelo_id or "").strip().lower())
