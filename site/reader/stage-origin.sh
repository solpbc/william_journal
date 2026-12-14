#!/usr/bin/env bash
set -euo pipefail

validate_keep_revisions() {
    local value=$1
    if [[ ! "$value" =~ ^[1-9][0-9]*$ ]] || (( value < 2 )); then
        echo "WILLIAM_KEEP_REVISIONS must be an integer >= 2." >&2
        return 2
    fi
}

resolve_live_revision() {
    local url=$1
    local body
    body=$(curl -fsS --retry 3 --retry-all-errors --retry-delay 1 --max-time 5 "$url") || return 1
    python3 -c '
import json, re, sys
data = json.load(sys.stdin)
rev = data.get("revision") if isinstance(data, dict) else None
if not isinstance(rev, str) or not re.fullmatch(r"[0-9a-f]{40}", rev):
    sys.exit(1)
print(rev)
' <<< "$body"
}

prune_old_revisions() {
    local current_rev=$1
    local keep_revisions=$2
    local releases_dir=${WILLIAM_RELEASES_DIR:-/etc/nginx/william-reader-releases}
    local canned_root=${WILLIAM_CANNED_DIR:-/etc/nginx/william-reader-canned}
    local live_url=${WILLIAM_LIVE_RELEASE_URL-https://williams-journal.org/.well-known/journal-release}

    declare -A keep=()
    keep["$current_rev"]=1

    local skip_retirement=0
    if [[ -n "$live_url" ]]; then
        local live_rev
        if live_rev=$(resolve_live_revision "$live_url"); then
            keep["$live_rev"]=1
        else
            echo "WARNING: could not verify live revision from $live_url; skipping old revision retirement." >&2
            skip_retirement=1
        fi
    fi

    if [[ "$skip_retirement" -eq 0 ]]; then
        local staged_revs
        staged_revs=$(
            find "$releases_dir" -maxdepth 1 -type f -name '*.conf' -printf '%T@ %f\n' \
                | sort -rn \
                | awk '{ sub(/\.conf$/, "", $2); if ($2 ~ /^[0-9a-f]{40}$/) print $2 }'
        )
        if ! grep -Fxq "$current_rev" <<< "$staged_revs"; then
            echo "Refusing to prune: current revision $current_rev missing from $releases_dir." >&2
            return 1
        fi

        local staged_rev
        while IFS= read -r staged_rev; do
            [[ -n "$staged_rev" ]] || continue
            if (( ${#keep[@]} >= keep_revisions )); then
                break
            fi
            keep["$staged_rev"]=1
        done <<< "$staged_revs"

        local release_revs canned_revs container_revs image_revs existing_revs
        release_revs=$(find "$releases_dir" -maxdepth 1 -type f -name '*.conf' -printf '%f\n' | sed 's/\.conf$//')
        canned_revs=$(find "$canned_root" -maxdepth 1 -mindepth 1 -type d -printf '%f\n')
        container_revs=$(docker ps -a --format '{{.Names}}' | sed -n 's/^william-reader-\([0-9a-f]\{40\}\)$/\1/p')
        image_revs=$(docker images --format '{{.Repository}}:{{.Tag}}' | sed -n 's/^william-reader:\([0-9a-f]\{40\}\)$/\1/p')
        existing_revs=$(printf '%s\n%s\n%s\n%s\n' "$release_revs" "$canned_revs" "$container_revs" "$image_revs" | sort -u)

        declare -A retire=()
        local existing_rev
        while IFS= read -r existing_rev; do
            [[ "$existing_rev" =~ ^[0-9a-f]{40}$ ]] || continue
            if [[ -z "${keep[$existing_rev]+x}" ]]; then
                retire["$existing_rev"]=1
            fi
        done <<< "$existing_revs"

        if (( ${#retire[@]} > 0 )); then
            local backup_dir routes_changed old_rev
            backup_dir=$(mktemp -d)
            routes_changed=0
            for old_rev in "${!retire[@]}"; do
                if [[ -e "$releases_dir/$old_rev.conf" ]]; then
                    mv "$releases_dir/$old_rev.conf" "$backup_dir/$old_rev.conf"
                    routes_changed=1
                fi
            done
            if [[ "$routes_changed" -eq 1 ]]; then
                if ! nginx -t || ! systemctl reload nginx; then
                    for old_rev in "${!retire[@]}"; do
                        if [[ -e "$backup_dir/$old_rev.conf" ]]; then
                            mv "$backup_dir/$old_rev.conf" "$releases_dir/$old_rev.conf"
                        fi
                    done
                    rm -rf "$backup_dir"
                    echo "nginx config test or reload failed during revision retirement; routes restored." >&2
                    return 1
                fi
            fi
            rm -rf "$backup_dir"

            for old_rev in "${!retire[@]}"; do
                rm -rf "$canned_root/$old_rev"
                if docker container inspect "william-reader-$old_rev" >/dev/null 2>&1; then
                    docker rm -f "william-reader-$old_rev" >/dev/null
                fi
                if docker image inspect "william-reader:$old_rev" >/dev/null 2>&1; then
                    docker rmi "william-reader:$old_rev" >/dev/null
                fi
            done
        fi
    fi

    docker image prune -f >/dev/null
    docker builder prune -af --max-used-space=2GB >/dev/null
}

if [[ "${WILLIAM_STAGE_LIB_ONLY:-0}" == "1" ]]; then
    return 0
fi

revision=${1:?Pass the full release commit SHA}
if [[ ! "$revision" =~ ^[0-9a-f]{40}$ ]]; then
    echo "Expected a full SHA-1 commit ID." >&2
    exit 2
fi
keep_revisions=${WILLIAM_KEEP_REVISIONS-3}
validate_keep_revisions "$keep_revisions"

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
    identity=${WILLIAM_IDENTITY_KEY:-/var/lib/william-reader/identity/private.pem}
    if [[ ! -f "$identity" || -L "$identity" ]]; then
        echo "The reader identity key must be a regular file outside the public clone." >&2
        exit 1
    fi
    DOCKER_BUILDKIT=1 docker build \
        --secret "id=william_ca,src=$identity" \
        --build-arg "REVISION=$revision" \
        --build-arg WILLIAM_READER_PRIVATE=1 \
        -f "$source_dir/site/reader/Dockerfile" -t "$image" "$source_dir" </dev/null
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

# Answers the read-only reader cannot give, captured at build by canned.py.
# They come from this revision's image. A "fill" path the reader answers
# itself is left to the reader; a "replace" path is always served.
canned="/etc/nginx/william-reader-canned/$revision"
canned_locations=
rm -rf "$canned.next"
install -d -m 0755 "$canned.next"
if docker run --rm --network none --entrypoint cat "$image" /canned/routes.tsv >"$canned.next/routes.tsv" 2>/dev/null </dev/null; then
    while IFS=$'\t' read -r path file mode; do
        if [[ ! "$path" =~ ^/app/[a-z0-9/_-]+$ || ! "$file" =~ ^[a-z0-9-]+\.json$ || ! "${mode:-fill}" =~ ^(fill|replace)$ ]]; then
            echo "Unexpected canned route: $path $file" >&2
            exit 1
        fi
        code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 \
            -H 'Host: read.williams-journal.org' "http://$ip:8080$path" </dev/null || true)
        if [[ "${mode:-fill}" == fill && "$code" == 200 ]]; then
            echo "The reader answers $path itself; serving its answer."
            continue
        fi
        docker run --rm --network none --entrypoint cat "$image" "/canned/$file" >"$canned.next/$file" </dev/null
        python3 -c 'import json, sys; json.load(open(sys.argv[1]))' "$canned.next/$file"
        chmod 0644 "$canned.next/$file"
        canned_locations+="
    location = /$revision$path {
        types { }
        default_type application/json;
        alias $canned/$file;
        add_header X-William-Revision $revision always;
    }"
    done <"$canned.next/routes.tsv"
fi
rm -rf "$canned"
mv "$canned.next" "$canned"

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
    add_header X-William-Revision $revision always;$canned_locations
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

prune_old_revisions "$revision" "$keep_revisions"

printf 'Origin ready for %s\n' "$revision"
