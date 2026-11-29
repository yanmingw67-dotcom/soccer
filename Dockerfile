FROM ghcr.io/astral-sh/uv:0.12.18@sha256:3adc3706091ce7c2fe595e669628caedd6d951551b92b258b7e7dbe06d9440bc AS uv-tools

FROM python:3.12.14-slim-bookworm@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e AS base
COPY --from=uv-tools /uv /usr/local/bin/uv
WORKDIR /app
ENV OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 UV_PYTHON_DOWNLOADS=never
RUN groupadd --gid 10001 fra && useradd --uid 10001 --gid fra --no-create-home fra \
    && install -d -m 0700 -o fra -g fra /var/lib/fra/raw
COPY pyproject.toml uv.lock .python-version ./
USER fra

FROM base AS verification
USER root
RUN uv sync --locked
COPY alembic.ini ./
COPY backend ./backend
COPY tests ./tests
USER fra
CMD ["pytest", "-v", "-p", "no:cacheprovider", "tests/integration/test_postgres.py", "tests/integration/test_p1_history.py", "tests/integration/test_p1_evidence.py", "tests/integration/test_p2_research.py", "tests/integration/test_p2_r1.py"]

FROM base AS runtime
USER root
RUN uv sync --locked --no-dev
COPY alembic.ini ./
COPY backend ./backend
USER fra
EXPOSE 8000
CMD ["python", "-m", "backend.app"]
