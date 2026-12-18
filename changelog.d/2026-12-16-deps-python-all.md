### Changed — dependency batch: FastAPI 0.168.1, mammoth 1.13.1 and the development tools

Dependabot's weekly `python-all` group (#382) lands in one pull request, with
`requirements.lock` recompiled through the `deps-lock` workflow. Dependabot
raises the floors in `requirements.txt` only to releases past the three-day
cooldown in `.github/dependabot.yml`, but `deps-lock` keeps none: where a
locked version falls below a raised floor, it takes the newest release. When
it compiled the lock on 2026-12-16, it took FastAPI 0.168.1, published on
2026-12-14, where the floor names 0.167.0. What the image ships now:

- **FastAPI 0.168.1** (from 0.165.2) adds new ways to declare dependencies:
  lifespan dependencies, `Annotated` dependencies in `dependencies=` lists
  and dependencies written as context managers. FileMorph uses none of them;
  its own dependencies, such as the database session (`get_db`), work as
  before. FastAPI now needs typing-extensions 4.13.0 or newer (the image
  ships 4.16.0).
- **mammoth 1.13.1** (from 1.13.0) escapes HTML tag and entity characters in
  its Markdown writer. FileMorph calls only its HTML conversion, on the way
  from DOCX to PDF, not the Markdown writer.

The floors for uvicorn, pikepdf, SQLAlchemy and OpenTelemetry API rise to the
versions the image already ships. Development tools: ruff 0.17.7, uv 0.13.14
(`requirements-uv.lock` regenerated) and pytest-xdist 3.9.0.
