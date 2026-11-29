# One image definition for every Plumbline process.
#   MODEL=minilm-l6-v2       API image with that model at /models/current
#   MODEL=none               tools image: checker, index load, backup, restore
FROM docker.io/library/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY requirements.lock /tmp/requirements.lock
# The optional secrets let a build behind a proxy pass a pip.conf and a CA
# bundle without either entering an image layer.
RUN --mount=type=secret,id=pipconf,target=/etc/pip.conf,required=false \
    --mount=type=secret,id=ca,target=/etc/ssl/certs/build-ca.pem,required=false \
    pip install --no-deps -r /tmp/requirements.lock && rm /tmp/requirements.lock
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin plumbline
WORKDIR /app
COPY plumbline /app/plumbline

FROM base AS tools
USER 10001
ENTRYPOINT ["python", "-m"]
CMD ["plumbline.checker"]

FROM base AS api
ARG MODEL
COPY data/models/${MODEL}/manifest.json data/models/${MODEL}/model.onnx data/models/${MODEL}/tokenizer.json /models/current/
ENV PLUMBLINE_MODEL_DIR=/models/current
USER 10001
EXPOSE 8080
ENTRYPOINT ["python", "-m", "plumbline.api"]
