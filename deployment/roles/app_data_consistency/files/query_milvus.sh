#!/bin/bash
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
# Sums the entity count over every collection of one Milvus database through the
# RESTful API and prints the total on the last line as DATA_COUNT=<n>.
#
# It counts with a count(*) query, not with the collection statistics, which
# only include flushed segments and so lag behind recent inserts.
#
# The credentials reach curl as a temporary header file, never as a
# command-line argument, so they do not appear in the container's process
# arguments; a header file is read verbatim, so the password needs no quoting.
set -euo pipefail

readonly API="${MILVUS_URL}/v2/vectordb"

umask 077
AUTH_HEADER=$(mktemp)
readonly AUTH_HEADER
trap 'rm -f "$AUTH_HEADER"' EXIT
printf 'Authorization: Bearer %s:%s\n' "$MILVUS_USERNAME" "$MILVUS_PASSWORD" >"$AUTH_HEADER"

call() {
  local answer
  answer=$(curl -sS --fail-with-body -H "@${AUTH_HEADER}" -X POST "${API}/$1" \
    -H "Content-Type: application/json" --data-binary "$2")
  if [ "$(printf '%s' "$answer" | jq -r '.code')" != "0" ]; then
    echo "Milvus answered $1 with: ${answer}" >&2
    exit 1
  fi
  if ! printf '%s' "$answer" | jq -ec '.data | arrays'; then
    echo "Milvus answered $1 without a data array: ${answer}" >&2
    exit 1
  fi
}

collections=$(call collections/list "$(jq -nc --arg db "$MILVUS_DB" '{dbName: $db}')")

total=0
while IFS= read -r collection; do
  [ -n "$collection" ] || continue
  count=$(call entities/query "$(jq -nc --arg db "$MILVUS_DB" --arg c "$collection" \
    '{dbName: $db, collectionName: $c, filter: "", outputFields: ["count(*)"]}')" |
    jq -r '.[0]["count(*)"] // empty')
  case "$count" in
    '' | *[!0-9]*)
      echo "unexpected entity count for collection ${collection}: '${count}'" >&2
      exit 1
      ;;
  esac
  echo "collection ${collection} holds ${count} entities"
  total=$((total + count))
done < <(printf '%s' "$collections" | jq -r '.[]')

echo "DATA_COUNT=${total}"
