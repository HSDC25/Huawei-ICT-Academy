#!/bin/bash
set -u
. /workspace/bukaopu/.env
U=https://dge2urnm-8080.devbridge-s2.hwtunnel.com
F=/tmp/t_80.mp4
SIZE=$(stat -c%s "$F")
START=$(date +%s)
INIT=$(curl -s -m 25 -X POST -H "x-access-token: $ACCESS_TOKEN" -H 'Content-Type: application/json' -d "{\"filename\":\"t_80.mp4\",\"size_bytes\":$SIZE,\"content_type\":\"video/mp4\"}" "$U/api/uploads/init")
ID=$(echo "$INIT" | python3 -c 'import json,sys;print(json.load(sys.stdin)["upload_id"])')
CS=$(echo "$INIT" | python3 -c 'import json,sys;print(json.load(sys.stdin)["chunk_size"])')
echo "init id=$ID chunk=$CS size=$SIZE"
N=$(( (SIZE + CS - 1) / CS ))
for i in $(seq 0 $((N-1))); do
  dd if="$F" bs=$CS skip=$i count=1 of=/tmp/chunk.bin 2>/dev/null
  CODE=$(curl -s -X PUT -o /dev/null -w '%{http_code}' -m 25 -H "x-access-token: $ACCESS_TOKEN" -H 'Content-Type: application/octet-stream' --data-binary @/tmp/chunk.bin "$U/api/uploads/$ID/chunks/$i")
  echo "chunk $i/$((N-1)) code=$CODE t=$(date +%s)"
  [ "$CODE" = "200" ] || { echo CHUNK-FAIL; exit 1; }
done
curl -s -m 25 -X POST -H "x-access-token: $ACCESS_TOKEN" "$U/api/uploads/$ID/complete"; echo
for k in $(seq 1 150); do
  ST=$(curl -s -m 15 -H "x-access-token: $ACCESS_TOKEN" "$U/api/uploads/$ID/status")
  S=$(echo "$ST" | python3 -c 'import json,sys;print(json.load(sys.stdin).get("state"))')
  echo "poll $k state=$S"
  if [ "$S" = "ready" ] || [ "$S" = "failed" ]; then echo "$ST" > /tmp/chunk_result.json; break; fi
  sleep 2
done
echo "elapsed=$(( $(date +%s) - START ))s"
