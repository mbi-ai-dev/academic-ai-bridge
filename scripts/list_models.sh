#!/bin/bash


curl -sf ${BASE_URL:-"https://aai-bridge.mbi-ai.dev/v1"}/models \
  -H "Authorization: Bearer $AAI_BRIDGE_API_KEY" \
  | jq '.data[] | .id'
