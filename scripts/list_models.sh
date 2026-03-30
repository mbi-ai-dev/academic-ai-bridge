#!/bin/bash

curl -sf http://bridge-blau.1251000.xyz/v1/models \
  -H "Authorization: Bearer $BRIDGE_TOKEN" \
  -H "X-Client-ID: $CLIENT_ID" \
  -H "X-Client-Secret: $CLIENT_SECRET" \
  | jq '.data[] | .id'
