FROM debian:bookworm-slim AS prepare
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl python3 && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/solstone
COPY site/reader/release.json /release.json
RUN python3 -c 'import json; r=json.load(open("/release.json")); open("/tmp/package","w").write(r["url"]); open("/tmp/sha","w").write(r["sha256"]+"  /tmp/journal.tgz\n")' && \
    curl -fsSL --retry 3 "$(cat /tmp/package)" -o /tmp/journal.tgz && sha256sum -c /tmp/sha && \
    tar xzf /tmp/journal.tgz --wildcards 'bin/solstone-core' 'lib/solstone_journal_models/assets/geo/area-tier.bin' 'share/*' && rm /tmp/journal.tgz
COPY build/journal/ /journal/
COPY tools/stamp.py site/reader/prepare.py /tools/
RUN python3 /tools/prepare.py

FROM debian:bookworm-slim
COPY --from=prepare /opt/solstone /opt/solstone
COPY --from=prepare /journal /journal
COPY site/reader/start.sh /start.sh
ARG REVISION
RUN test -n "$REVISION" && printf '%s\n' "$REVISION" >/revision && mkdir /empty && chmod 0555 /empty
ENV HOME=/empty TZ=Europe/London
EXPOSE 8080
ENTRYPOINT ["/bin/sh","/start.sh"]
