#!/usr/bin/env bash
set -euo pipefail

revision=${1:?Pass the full release commit SHA}
if [[ ! "$revision" =~ ^[0-9a-f]{40}$ ]]; then
    echo "Expected a full SHA-1 commit ID." >&2
    exit 2
fi

directory=/var/lib/william-reader
source_dir="$directory/source"
network=william-reader
image="william-reader:$revision"
container="william-reader-$revision"
route="/etc/nginx/william-reader-releases/$revision.conf"
exec 9>"$directory/stage.lock"
flock -x 9

if ! docker image inspect "$image" >/dev/null 2>&1; then
    git -C "$source_dir" fetch --depth 1 origin "$revision" </dev/null
    git -C "$source_dir" switch --detach "$revision" </dev/null
    docker build --build-arg "REVISION=$revision" -f "$source_dir/site/reader/Dockerfile" -t "$image" "$source_dir" </dev/null
fi
if [[ $(docker run --rm --network none --entrypoint cat "$image" /revision </dev/null) != "$revision" ]]; then
    echo "Image revision does not match the requested release." >&2
    exit 1
fi
if ! docker network inspect "$network" >/dev/null 2>&1; then
    docker network create --internal "$network"
fi
if [[ $(docker network inspect -f '{{.Internal}}' "$network") != true ]]; then
    echo "The reader must run on an internal Docker network." >&2
    exit 1
fi
if docker container inspect "$container" >/dev/null 2>&1; then
    if [[ $(docker inspect --format '{{.Image}}' "$container") != "$(docker image inspect --format '{{.Id}}' "$image")" ]]; then
        echo "Existing reader container does not use the verified image." >&2
        exit 1
    fi
    docker start "$container" </dev/null
else
    docker run -d --name "$container" --network "$network" --read-only --restart unless-stopped \
        --log-driver none "$image" </dev/null
fi
ip=$(docker inspect --format '{{(index .NetworkSettings.Networks "william-reader").IPAddress}}' "$container")
if [[ ! "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Could not find the reader within its isolated network." >&2
    exit 1
fi
shell=$(curl -fsS --retry 15 --retry-all-errors --retry-delay 1 --max-time 5 \
    -H 'Host: read.williams-journal.org' "http://$ip:8080/api/shell")
python3 -c 'import json, sys; assert json.load(sys.stdin)["clock"]["today"] == "20251231"' <<< "$shell"

install -d -m 0755 "$(dirname "$route")"
candidate=$(mktemp "$route.XXXXXXXX")
if [[ -f "$route" ]]; then
    cp "$route" "$candidate.previous"
fi
cat > "$candidate" <<CONF
location ^~ /$revision/ {
    if (\$request_uri !~ "^/$revision(/.*)\$") { return 404; }
    set \$reader_uri \$1;
    proxy_pass http://$ip:8080\$reader_uri;
    proxy_set_header Host read.williams-journal.org;
    proxy_set_header Accept \$http_accept;
    proxy_set_header Accept-Language \$http_accept_language;
    proxy_set_header Range \$http_range;
    proxy_set_header If-Range \$http_if_range;
    proxy_set_header If-None-Match \$http_if_none_match;
    proxy_set_header Content-Type \$http_content_type;
    proxy_set_header Connection "";
    add_header X-William-Revision $revision always;
}
CONF
chmod 0644 "$candidate"
mv "$candidate" "$route"
if ! nginx -t || ! systemctl reload nginx; then
    if [[ -f "$candidate.previous" ]]; then
        mv "$candidate.previous" "$route"
    else
        unlink "$route"
    fi
    exit 1
fi
if [[ -f "$candidate.previous" ]]; then
    unlink "$candidate.previous"
fi
curl -fsS --retry 8 --retry-all-errors --retry-delay 1 --max-time 5 \
    "http://127.0.0.1:18080/$revision/api/shell" >/dev/null
printf 'Origin ready for %s\n' "$revision"
