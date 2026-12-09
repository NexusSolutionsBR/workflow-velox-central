FROM python:3.11-slim

WORKDIR /app

# pango/harfbuzz: WeasyPrint (PDF do relatório gerado no servidor)
# fonts-lato: fonte do relatório disponível offline
# libreoffice-writer-nogui: Gerador de Relatórios (DOCX → PDF); fonts-liberation/carlito:
# métricas de Arial/Calibri, para o PDF sair com a mesma diagramação do Word
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 \
    fonts-lato \
    libreoffice-writer-nogui fonts-liberation fonts-crosextra-carlito \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1

CMD ["fastapi", "run", "app/main.py", "--port", "3000", "--host", "0.0.0.0"]
