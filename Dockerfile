FROM python:3.11-slim

# gcc/libpq-dev: required by some deepagents/LangSmith transitive deps
# pdfplumber/pypdf work without extra system packages on slim
RUN apt-get update && apt-get install -y \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# Application code
COPY backend/   ./backend/
COPY frontend/  ./frontend/

# .gemini/skills/SKILL.md is read by seed_skill_into_store() at startup
# and seeded into the InMemoryStore at /skills/mf-annual-report-extractor/SKILL.md
COPY .gemini/   ./.gemini/

ENV PORT=8080
EXPOSE 8080

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8080"]
