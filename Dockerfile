FROM alpine:3.25 AS runtime

RUN apk add --no-cache tzdata libxml2 libxslt python3 pipx

FROM runtime AS downloader-runtime

ARG SCSD_VERSION

RUN apk add --no-cache --virtual .build-deps libxml2-dev libxslt-dev gcc musl-dev python3-dev \
    && pipx install --global "scsd${SCSD_VERSION:+==${SCSD_VERSION}}" \
    && apk del .build-deps \
    && mkdir /data /config

COPY docker/entry.sh /root/entry.sh
COPY docker/auto_update.sh /opt/auto_update.sh
COPY docker/run.sh /opt/run.sh
COPY docker/scsd_auth /usr/local/bin/scsd_auth

ARG SCSD_IMAGE_TAG=""
ENV SCSD_IMAGE_TAG=${SCSD_IMAGE_TAG}

VOLUME ["/data", "/config"]

FROM downloader-runtime AS api

RUN apk add --no-cache s6-overlay \
    && pipx inject --global scsd 'scsd[web]' \
    && touch /.scsd_web

COPY docker/s6-rc.d/ /etc/s6-overlay/s6-rc.d/
COPY docker/user-bundles.d/ /etc/s6-overlay/user-bundles.d/
RUN chmod 755 /etc/s6-overlay/s6-rc.d/crond/run /etc/s6-overlay/s6-rc.d/scsd-web/run

ENV S6_KEEP_ENV=1 S6_BEHAVIOUR_IF_STAGE2_FAILS=2

EXPOSE 8000
ENTRYPOINT ["/init"]

# Keep the downloader last so it remains the default build target.
FROM downloader-runtime AS downloader

ENTRYPOINT ["/bin/sh", "/root/entry.sh"]
