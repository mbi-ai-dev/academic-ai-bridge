#!/bin/bash

# curl -s -v https://aai-bridge.mbi-ai.dev/v1/chat/completions \
curl -s -v http://localhost:5001/v1/chat/completions \
  -H "Authorization: Bearer $AAI_BRIDGE_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "o3",
    "messages": [
      {
        "role": "user",
        "content": "What is the weather like in Vienna right now?"
      }
    ],
    "tools": [
      {
        "type": "function",
        "function": {
          "name": "get_current_weather",
          "description": "Get the current weather for a given location",
          "parameters": {
            "type": "object",
            "properties": {
              "location": {
                "type": "string",
                "description": "City name, e.g. Vienna"
              },
              "unit": {
                "type": "string",
                "enum": ["celsius", "fahrenheit"]
              }
            },
            "required": ["location"]
          }
        }
      }
    ],
    "tool_choice": "auto"
  }' | jq .
