# SGI - Sistema de Gestao de Atividades Complementares

Aplicacao web para gestao de Atividades Complementares (AC) e, quando aplicavel, ACEX. O SGI separa a validacao docente da confirmacao institucional e aplica regras academicas por curso e grade.

## Componentes

- `backend/app/`: API FastAPI e regras da aplicacao.
- `backend/migrations/sql/`: migracoes PostgreSQL controladas pelo Flyway.
- `backend/scripts/`: utilitarios do produto, incluindo inicializacao administrativa e preflight de schema.
- `backend/tests/`: testes do backend.
- `frontend/app/`: aplicacao Next.js.
- `frontend/tests/` e arquivos `*.test.*`: testes de navegador e unitarios.

## Dependencias

- Python e pacotes em `backend/requirements.txt` (testes: `backend/requirements-dev.txt`).
- PostgreSQL e Flyway. Configuracao de migracoes: `backend/migrations/flyway.conf`.
- Node.js e npm, com dependencias em `frontend/package.json` e `frontend/package-lock.json`.
- Servidor ASGI Uvicorn, fixado em `backend/requirements.txt` para o runtime demonstrativo.

## Configuracao

O backend usa `SGI_DATABASE_URL` (ou `DATABASE_URL`) para a conexao PostgreSQL. Fora dos ambientes locais/de teste, exige `SGI_SESSION_SECRET` e configuracoes adicionais de identidade, SMTP e armazenamento, conforme os recursos habilitados.

Arquivos `.env`, credenciais, dados de certificados, relatorios gerados e bancos de teste nao devem ser versionados. O backend usa, por padrao, `var/sgi/certificate_uploads` e `var/sgi/report_artifacts`, ou os caminhos externos indicados por `SGI_CERTIFICATE_UPLOAD_DIR` e `SGI_REPORT_ARTIFACT_DIR`. Planeje volumes persistentes fora do codigo na implantacao.

## Desenvolvimento e verificacao

Na raiz do projeto:

```powershell
python -m pip install -r backend/requirements-dev.txt
python -m pytest backend/tests
npm --prefix frontend ci
npm --prefix frontend run test
npm --prefix frontend run build
```

Os testes que dependem de PostgreSQL ou do navegador exigem infraestrutura adequada. O comando `npm run test:e2e`, executado na pasta `frontend`, utiliza `frontend/scripts/run-playwright-e2e.ps1` e PowerShell, portanto nao constitui um teste portavel para Linux sem adaptacao.

**Importante:** a migracao Flyway e o bootstrap administrativo devem ser executados por procedimentos controlados, com banco correto e credenciais fornecidas fora do repositório. Nao execute migracoes automaticamente durante o build.

## Escopo deste repositorio

Este repositorio versiona codigo e ferramentas vinculadas ao produto. Documentos cientificos, metodologia de agentes de IA, scripts pessoais de sessao, evidencias de ondas e artefatos gerados sao mantidos separadamente do GitHub.
