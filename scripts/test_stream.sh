#!/bin/bash

curl -v http://bridge-blau.1251000.xyz/v1/chat/completions \
  -H "Authorization: Bearer $BRIDGE_TOKEN" \
  -H "X-Client-ID: $CLIENT_ID" \
  -H "X-Client-Secret: $CLIENT_SECRET" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-4o",
    "messages": [{"role": "user", "content": "Hello!"}],
    "stream": true
  }' \
  --no-buffer
