# ----------------------------------------------------------------------------
# Stage 1 — builder (compilers + dev headers; never shipped)
# ----------------------------------------------------------------------------
# Some Python wheels need to compile C extensions at install time if no
# prebuilt manylinux wheel matches the target platform — e.g.
# ``cryptography`` on older glibc builds, anything that uses ``cffi``, and
# ``pillow-heif`` on an architecture it ships no wheel for (it ships x86_64
# and aarch64 wheels, so neither the amd64 image CI builds nor an arm64
# build compiles it). Pinning the compile toolchain to a
# throwaway stage means the final image never ships ``build-essential``,
# ``libheif-dev``, ``libffi-dev`` or ``libssl-dev`` — saving ~250-300 MB
# of installed size and removing the corresponding attack surface (no
# gcc / ld / make on the running container, no header tree for an
# attacker who lands inside the FS to probe against).
#
# ``libheif-dev`` serves only that ``pillow-heif`` source build, which needs
# libheif 1.23.7 or newer (pillow-heif's C source stops with an ``#error``
# below it); Debian 13 has it since DSA-6706-1 (2026-12-11). The build finds
# Debian's headers only through ``pkg-config``. ``libheif1`` in the runtime
# stage is the other half of this fallback.
#
# The installed Python tree lives in ``/opt/venv`` so the runtime stage
# can ``COPY --from=builder /opt/venv /opt/venv`` in one shot rather than
# fishing site-packages out of the system Python prefix.
# Pinned to python:3.14-slim-trixie (tag kept here for human readability; digest
# is the enforcement). The tag names the Debian release, so the next release
# never arrives as a mere digest bump; that move is made by hand, Dependabot
# does not propose it. Comment moved off the FROM line because newer BuildKit
# parsers count trailing comments as a fourth argument and reject the directive
# with "FROM requires either one or three arguments".
FROM python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS builder

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
      build-essential \
      pkg-config \
      libheif-dev \
      libffi-dev \
      libssl-dev && \
    rm -rf /var/lib/apt/lists/*

# Dedicated venv so the runtime COPY is one directory tree (vs.
# ``/usr/local/lib/python3.14/site-packages`` mixed with system files).
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

# Installs from ``requirements.lock``, not ``requirements.txt``: the lockfile
# pins exact versions with hashes, so two builds of the same commit install
# byte-identical dependencies and a compromised or re-uploaded wheel fails the
# hash check. ``--require-hashes`` makes that a hard requirement rather than a
# suggestion — pip refuses to install anything unpinned or unhashed.
#
# The lockfile must be compiled on the same Python version as the base image
# above (environment markers resolve per version). ``ci.yml`` gates both that
# and drift against ``requirements.txt``; the ``deps-lock`` workflow
# regenerates it. See ``scripts/check_python_version.py``.
#
# Layer-cache friendly: the lockfile first, then the rest. A lockfile edit
# invalidates this layer; an application-code edit does not (the COPY . . in
# the runtime stage is a separate layer).
COPY requirements.lock .
RUN pip install --require-hashes -r requirements.lock


# ----------------------------------------------------------------------------
# Stage 2 — base image (filemorph:latest) — runtime libs only
# ----------------------------------------------------------------------------
# Pure-Python conversion stack: ffmpeg for media (libheif1 only for the
# no-wheel HEIC fallback), Cairo / Pango for WeasyPrint, Ghostscript for the
# PDF/A-2b re-render path. Self-hosters who only convert images, audio,
# video, markdown, or txt — and who accept the mammoth+WeasyPrint fidelity
# ceiling for docx→pdf — pull this tag.
#
# Runtime-only apt set (no ``*-dev`` headers, no ``build-essential``):
#   - ffmpeg: audio/video conversion + compression
#   - ghostscript: PDF/A-2b re-render path (``app/converters/_ghostscript.py``);
#     pdfa.py falls back to markup-only when gs is missing, but we ship it
#     so the upgrade path is on by default.
#   - libheif1: what a ``pillow-heif`` compiled by the builder-stage
#     fallback links against (see the builder's ``libheif-dev`` note). The
#     prebuilt wheel, which amd64 and arm64 install, bundles its own
#     libheif, libde265 and x265 and loads them from ``pillow_heif.libs/``,
#     so on those architectures nothing loads this package. If pillow-heif
#     cannot be imported at all, HEIC is not offered as an input format.
#   - libcairo2 / libpangocairo-1.0-0 / libgdk-pixbuf-2.0-0 /
#     pango1.0-tools: WeasyPrint native dependency tree.
#   - curl: in-container ``HEALTHCHECK`` driver (docker-compose.yml uses
#     ``curl -f http://localhost:8000/api/v1/health``). Docker starts each
#     check the way it starts a ``docker exec`` command, with the
#     container's environment, so curl's program is execute-only too, as
#     tini's is: the check runs non-dumpable. That needs docker-compose.yml's
#     ``cap_drop: [ALL]``: with Docker's default capabilities, the process
#     starting the check holds CAP_DAC_OVERRIDE and can read the program.
#   - tini: the container's init, PID 1 (see ENTRYPOINT below). Its program
#     is execute-only for everyone but root; dpkg-statoverride keeps that
#     mode through a package update.
# ``libssl3t64`` and ``libffi8`` are already present in the base image
# (Python's _ssl + cffi need them) so we don't reinstall them here.
# Pinned to python:3.14-slim-trixie (same image as builder; digest is the enforcement).
FROM python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS base

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
      ffmpeg \
      ghostscript \
      libheif1 \
      libcairo2 \
      libpangocairo-1.0-0 \
      libgdk-pixbuf-2.0-0 \
      pango1.0-tools \
      curl \
      tini && \
    dpkg-statoverride --update --add root root 0711 /usr/bin/tini && \
    dpkg-statoverride --update --add root root 0711 /usr/bin/curl && \
    rm -rf /var/lib/apt/lists/*

# Bring in the compiled Python tree from the builder stage. The venv's
# shebangs already point at ``/opt/venv/bin/python``; activating it via
# PATH means ``python``, ``pip``, ``uvicorn``, ``alembic``, etc. resolve
# to the venv binaries.
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Copy application code (separate layer from requirements so app edits
# don't invalidate the builder's pip-install layer).
COPY . .

# Ensure data directory exists and entrypoint is executable.
# sed removes Windows CRLF line endings in case the file was edited on Windows.
RUN mkdir -p data && \
    sed -i 's/\r$//' entrypoint.sh && \
    chmod +x entrypoint.sh

# Security: run as non-root user (principle of least privilege — PT-012).
# The app's code stays owned by root and, whatever the build folder's
# permissions, read-only for appuser; the app writes only to /app/data (the
# API key file entrypoint.sh creates on the first start) and to the temp dir.
RUN groupadd --system appuser && useradd --system --gid appuser appuser && \
    chmod -R go-w /app && \
    mkdir -p /app/data && chown -R appuser:appuser /app/data
USER appuser

EXPOSE 8000

# tini is PID 1 and starts entrypoint.sh, which hands over to uvicorn with
# exec. As an init does, it passes the signals the container gets on to
# uvicorn (docker stop's SIGTERM) and reaps every child process that ends
# after its parent. uvicorn ends its shutdown by raising the SIGTERM again;
# -e 143 has tini report that as exit code 0, as before. tini holds the
# container's environment, the app's secrets with it: a program its user
# can't read runs non-dumpable, so no other process of appuser can read
# tini's environment, as none can read the app's (app/main.py). env starts
# tini because the container's first process holds the capabilities Docker
# grants, CAP_DAC_OVERRIDE among the defaults, and could read the program;
# a program a non-root user starts holds none of them.
ENTRYPOINT ["/usr/bin/env", "--", "/usr/bin/tini", "-e", "143", "--", "/app/entrypoint.sh"]


# ----------------------------------------------------------------------------
# Stage 3 — office variant (filemorph:office)
# ----------------------------------------------------------------------------
# Adds LibreOffice headless + OFL metric-compatible fonts on top of the
# base image. Self-hosters who need Word-grade docx→pdf fidelity
# (footnotes, headers/footers, TOC, multi-section layout, multi-level
# numbered lists, equations, OLE) pull this tag. ~280 MB larger than the
# slim base. With FILEMORPH_OFFICE_ENGINE=auto (default), simple DOCX
# still routes through the fast mammoth pipeline; only docs with
# complex features delegate to LibreOffice.
#
# Font choice rationale:
#   - fonts-crosextra-carlito: OFL Calibri-metric — the default font in
#     every modern Word doc; rendering the document in Calibri-metric
#     Carlito preserves line breaks and pagination identically to Word.
#   - fonts-liberation: OFL Arial/Times/Courier-metric — the second most
#     common font family in Behörden / Kanzlei letterheads.
#   - fonts-dejavu-core: broad-coverage Latin / Greek / Cyrillic fallback
#     so Verwaltungsvorlagen with mixed language inserts don't reflow into
#     tofu.
# Microsoft's actual Calibri / Arial / Times are not redistributable; the
# metric-compat substitutes are the standard open-source path also taken
# by Stirling-PDF and the Collabora / Nextcloud Office stacks.
FROM base AS office
USER root
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
      libreoffice-core \
      libreoffice-writer \
      fonts-crosextra-carlito \
      fonts-liberation \
      fonts-dejavu-core && \
    rm -rf /var/lib/apt/lists/*
USER appuser
