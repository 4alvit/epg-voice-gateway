FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS build-base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
# Upgrade the pinned base for DSA-6549-1 (XZ), DSA-6607-1 (APT), DSA-6613-1 (zlib),
# DSA-6657-1 (zstd), DSA-6682-1 (openssl QUIC, CVE-2026-107494 and
# CVE-2026-124709), DSA-6693-1 (glibc, CVE-2026-136270) and DSA-6714-1 (shadow,
# CVE-2026-150246). The openssl, glibc and shadow fixes are only in
# trixie-security, so the upgrade needs an explicit security archive; the base
# pins trixie main.
# Disable download retries while the old APT client bootstraps its own fix;
# Debian signature verification stays enabled throughout.
RUN apt-get -o Acquire::Retries=0 update \
    && apt-get -o Acquire::Retries=0 -t trixie-security install --yes \
        --no-install-recommends --only-upgrade \
        apt=3.0.4 libapt-pkg7.0=3.0.4 liblzma5=5.8.1-1+deb13u2 \
        zlib1g=1:1.3.dfsg+really1.3.1-1+deb13u1 libzstd1=1.5.7+dfsg-1+deb13u1 \
        openssl=3.5.10-1~deb13u1 libssl3t64=3.5.10-1~deb13u1 \
        openssl-provider-legacy=3.5.10-1~deb13u1 \
        libc6=2.41-12+deb13u6 libc-bin=2.41-12+deb13u6 \
        passwd=1:4.17.5-0+deb13u1 login.defs=1:4.17.5-0+deb13u1 \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb

# Bootstrap only the official, hash-verified wheel before resolving/building anything.
COPY container/requirements-installer.txt /tmp/requirements-installer.txt
RUN python -m pip --isolated --disable-pip-version-check install --no-cache-dir \
    --only-binary=:all: --no-deps --require-hashes -r /tmp/requirements-installer.txt
COPY container/requirements-build.txt /tmp/requirements-build.txt
RUN python -m pip --isolated --disable-pip-version-check install --no-cache-dir \
    --only-binary=:all: --require-hashes -r /tmp/requirements-build.txt
# Export from the single reviewed lock without network resolution. Keep uv out
# of the runtime image; dependency PRs only need to update uv.lock.
FROM build-base AS lock-export
COPY container/requirements-export.txt /tmp/requirements-export.txt
RUN python -m pip --isolated --disable-pip-version-check install --no-cache-dir \
    --only-binary=:all: --no-deps --require-hashes -r /tmp/requirements-export.txt
COPY pyproject.toml uv.lock ./
RUN uv export --locked --offline --no-dev --no-emit-project -o /requirements.lock

FROM build-base AS runtime
COPY --from=lock-export /requirements.lock ./requirements.lock
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
# No runtime operation installs packages. Remove both copies of the installer,
# including ensurepip's bundled wheel and their otherwise vulnerable vendors.
RUN python -m pip --isolated --disable-pip-version-check install --no-cache-dir \
    --no-build-isolation --require-hashes -r requirements.lock \
    && python -m pip --isolated --disable-pip-version-check install --no-cache-dir \
        --no-build-isolation --no-deps . \
    && python -m pip --isolated --disable-pip-version-check check \
    && python -m pip --isolated --disable-pip-version-check uninstall --yes pip \
    && python -c 'import shutil, sysconfig; from pathlib import Path; shutil.rmtree(Path(sysconfig.get_path("stdlib")) / "ensurepip")' \
    && groupadd --gid 10001 gateway \
    && useradd --uid 10001 --gid 10001 --no-create-home gateway

USER 10001:10001
EXPOSE 8080

# Session URLs are bearer credentials: do not write request paths to access logs.
# One worker is required while playback sessions are stored in memory.
CMD ["uvicorn", "epg_voice_gateway.app:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-access-log"]
