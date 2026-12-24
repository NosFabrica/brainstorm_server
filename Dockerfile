ARG PYTHON_VERSION=3.12-slim-bookworm

FROM python:${PYTHON_VERSION} AS python-base

ENV POETRY_VERSION=2.3.4
ENV POETRY_HOME=/opt/poetry
ENV POETRY_VENV=/opt/poetry-venv

ENV POETRY_CACHE_DIR=/opt/.cache

FROM python-base AS poetry-base

# Creating a virtual environment just for poetry and install it with pip
RUN python3 -m venv "$POETRY_VENV" \
    && "$POETRY_VENV"/bin/pip install -U pip setuptools \
    && "$POETRY_VENV"/bin/pip install "poetry==${POETRY_VERSION}"

FROM python-base AS example-app

# Copy Poetry to app image
COPY --from=poetry-base ${POETRY_VENV} ${POETRY_VENV}

# Add Poetry to PATH
ENV PATH="${PATH}:${POETRY_VENV}/bin"

WORKDIR /app

# Copy Dependencies
COPY poetry.lock pyproject.toml ./

# [OPTIONAL] Validate the project is properly configured
# RUN poetry check

# Install Dependencies
RUN poetry install --no-interaction --no-cache --without dev --no-root
# A fixed path to the environment for start.sh; poetry's own has a hash in it.
RUN ln -s "$(poetry env info --path)" /opt/venv

# Copy Application
COPY . .

COPY start.sh /app/start.sh
CMD ["/app/start.sh"]