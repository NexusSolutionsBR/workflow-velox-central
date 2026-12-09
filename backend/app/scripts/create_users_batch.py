"""
Cria vários usuários de uma vez, cada um com uma senha aleatória de 8 caracteres
(letras maiúsculas e minúsculas, números e caractere especial — pelo menos um de cada).

As senhas aparecem uma única vez no final (só o hash vai para o banco) — anote e repasse
a cada pessoa. E-mails que já existem são pulados, então rodar de novo não duplica nada;
com --reset, quem já existe ganha uma senha nova (nome e role não mudam).

Uso:
  docker compose exec backend python -m app.scripts.create_users_batch            # cria
  docker compose exec backend python -m app.scripts.create_users_batch --dry-run  # só mostra
  docker compose exec backend python -m app.scripts.create_users_batch --reset    # cria + nova senha p/ quem já existe
"""

import secrets
import string
import sys

from sqlmodel import Session, SQLModel, select

from app.core.database import engine
from app.core.security import get_password_hash
from app.models.domain import User

ROLE = "OPERATOR"

# (nome completo, e-mail). Nomes terminados em "…" estão incompletos — o script se recusa a
# criar com nome cortado.
USUARIOS: list[tuple[str, str]] = [
    ("Camila Candido Gomes", "camila.gomes@veloxst.com.br"),
    ("Carolina Candido Gomes", "carolina.gomes@veloxst.com.br"),
    ("Leticia Dias Victorio de Araujo Santos", "leticia.santos@veloxst.com.br"),
    ("Tainara Carine de Oliveira Tonetto Moura", "tainara.moura@veloxst.com.br"),
    ("Vitória da Silva Gruhn", "vitoria.gruhn@veloxst.com.br"),
]

TAMANHO_SENHA = 8
# Sem caracteres que se confundem ao ler/ditar (0/O, 1/l/I) e só especiais fáceis de digitar
_MAIUSCULAS = "".join(c for c in string.ascii_uppercase if c not in "IO")
_MINUSCULAS = "".join(c for c in string.ascii_lowercase if c != "l")
_NUMEROS = "23456789"
_ESPECIAIS = "@#$%&*!?"


def senha_aleatoria() -> str:
    """Senha do gerador criptográfico com ao menos uma maiúscula, minúscula, número e especial."""
    grupos = [_MAIUSCULAS, _MINUSCULAS, _NUMEROS, _ESPECIAIS]
    todos = "".join(grupos)
    chars = [secrets.choice(g) for g in grupos]
    chars += [secrets.choice(todos) for _ in range(TAMANHO_SENHA - len(chars))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _listar(linhas: list[tuple[str, str, str]]) -> None:
    largura = max(len(e) for _, e, _ in linhas)
    for nome, email, senha in linhas:
        print(f"  {email.ljust(largura)}  senha: {senha}   ({nome})")


def main() -> None:
    dry_run = "--dry-run" in sys.argv
    reset = "--reset" in sys.argv

    incompletos = [nome for nome, _ in USUARIOS if nome.endswith("…")]
    if incompletos:
        print("❌ Complete estes nomes no script antes de rodar:")
        for nome in incompletos:
            print(f"   - {nome}")
        sys.exit(1)

    SQLModel.metadata.create_all(engine)
    criados: list[tuple[str, str, str]] = []
    redefinidos: list[tuple[str, str, str]] = []
    pulados: list[str] = []

    with Session(engine) as session:
        for nome, email in USUARIOS:
            email = email.strip().lower()
            existente = session.exec(select(User).where(User.email == email)).first()
            senha = senha_aleatoria()
            if existente:
                if not reset:
                    pulados.append(email)
                    continue
                if not dry_run:
                    existente.password = get_password_hash(senha)
                    session.add(existente)
                redefinidos.append((existente.name, email, senha))
                continue
            if not dry_run:
                session.add(User(name=nome.strip(), email=email, password=get_password_hash(senha), role=ROLE))
            criados.append((nome, email, senha))
        if not dry_run:
            session.commit()

    if dry_run:
        print("\n══════ SIMULAÇÃO (nada foi gravado) ══════")
    print(f"\nUsuários criados (role {ROLE}):")
    if criados:
        _listar(criados)
    else:
        print("  Nenhum usuário novo.")
    if redefinidos:
        print("\nSenha redefinida (já existiam):")
        _listar(redefinidos)
    if pulados:
        print("\nJá existiam (não alterados — use --reset para gerar senha nova):")
        for email in pulados:
            print(f"  - {email}")
    if (criados or redefinidos) and not dry_run:
        print("\n⚠️  Anote as senhas agora: elas não ficam salvas em lugar nenhum.")


if __name__ == "__main__":
    main()
