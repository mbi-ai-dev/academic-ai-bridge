#!/bin/bash -x

curl http://localhost:5001/v1/chat/completions \
  -H "Authorization: Bearer $AAI_BRIDGE_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-4o",
    "messages": [{"role": "user", "content": "Hello!"}]
  }'
