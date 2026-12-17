# No "# syntax=" line on purpose: it would pull a Dockerfile frontend by tag at build
# time. The frontend built into the pinned BuildKit (see app.yml) is used instead.
#
# Bases pinned by digest, written out in the FROM lines so Dependabot can bump them.
# Chainguard (Wolfi) images are rebuilt daily with upstream fixes; Debian-based
# Python images carried dozens of unfixed HIGH CVEs. Build and runtime digests are
# taken from the same day, so both run the same Python and the bytecode matches.

# ---------------------------------------------------------------- build
FROM cgr.dev/chainguard/python:latest-dev@sha256:3ae06efefdb836096760708648a27ed3977e9afc45f59f4961f10952990bf268 AS build
USER root
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt .
# Plain directory instead of a venv: a venv's interpreter symlink would point at
# /usr/local/bin/python, which does not exist in the runtime image.
RUN pip install --require-hashes --no-deps --target /opt/app/deps -r requirements.txt
COPY service/ /opt/app/service/
# Precompile now: at runtime the filesystem is read-only.
RUN python -m compileall -q /opt/app

# ---------------------------------------------------------------- runtime
# Python and its runtime libraries only: no shell, no package manager, nothing to
# exec into.
FROM cgr.dev/chainguard/python:latest@sha256:e236d0b4397bb55a0daa127df8734bba2a13c38305a71d1ffce4a3d0ba31b5fe AS runtime

COPY --from=build /opt/app /opt/app

ENV PYTHONPATH=/opt/app/deps:/opt/app \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    DRILL_HOOKS=off \
    HEALTH_FAIL_FILE=/tmp/health-fail

# Version last, so a new commit does not invalidate the layers above.
ARG APP_VERSION=dev
ENV APP_VERSION=${APP_VERSION}

WORKDIR /opt/app
# Numeric UID so Kubernetes can verify runAsNonRoot without a securityContext override.
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["/usr/bin/python", "-m", "service.main"]
