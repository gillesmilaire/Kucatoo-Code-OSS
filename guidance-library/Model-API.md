# Model API Reference — Kucatoo-Kimi-Code V1.09

> Extracted from V1.08 `config.py` and `app.py`.
> All endpoints are **OpenAI-compatible** (`/v1/chat/completions`).
> Use `openai.OpenAI(api_key=..., base_url=...)` with `model=model_id` and `stream=True`.

---

## Provider Base URLs

| Provider   | Base URL                                                  | Notes |
|------------|-----------------------------------------------------------|-------|
| `kimi`     | `https://api.kimi.com/coding/v1`                        | Kimi Code |
| `glm`      | `https://api.z.ai/api/coding/paas/v4`                     | Zhipu GLM (智谱) |
| `minimax`  | `https://api.minimax.io/v1`                               | MiniMax |
| `qwen`     | `https://dashscope-intl.aliyuncs.com/compatible-mode/v1`  | Alibaba Qwen (international) |
| `deepseek` | `https://api.deepseek.com`                                | DeepSeek |

---

## Models

### Default Model

```
DEFAULT_MODEL = "kimi-for-coding"
```

### Registered Models

| model_id               | Display Label        | Provider   | Env Var (API Key)    | Temperature | Description                           |
|------------------------|----------------------|------------|----------------------|-------------|---------------------------------------|
| `k3`                   | Kimi K3              | `kimi`     | `MOONSHOT_API_KEY`   | `1.0`       | Kimi K3 1M context, flagship          |
| `kimi-for-coding`      | kimi-for-coding      | `kimi`     | `MOONSHOT_API_KEY`   | `1.0`       | Kimi Code K2.7 256K context window    |
| `kimi-for-coding-highspeed` | Kimi K2.7 HighSpeed | `kimi`   | `MOONSHOT_API_KEY`   | `1.0`       | Kimi Code K2.7 low-latency variant    |
| `GLM-5.2`              | GLM 5.2              | `glm`      | `GLM_API_KEY`        | `0.2`       | Zhipu GLM 5.2 multimodal model        |
| `glm-5.2-code`         | GLM 5.2 Code         | `glm`      | `GLM_API_KEY`        | `0.2`       | Zhipu GLM 5.2 optimized for code gen  |
| `MiniMax-M3`           | MiniMax M3           | `minimax`  | `MINIMAX_API_KEY`    | `0.2`       | MiniMax M3 multimodal model           |
| `qwen3.7-max`          | Qwen 3.7 Max         | `qwen`     | `DASHSCOPE_API_KEY`  | `0.2`       | Alibaba Qwen 3.7 Max multimodal       |
| `qwen3.8-max`          | Qwen 3.8 Max         | `qwen`     | `DASHSCOPE_API_KEY`  | `0.2`       | Alibaba Qwen 3.8 Max multimodal flagship (vision, tools, thinking toggle + reasoning effort) |
| `deepseek-v4-pro`      | DeepSeek V4 Pro      | `deepseek` | `DEEPSEEK_API_KEY`   | `0.2`       | DeepSeek V4 Pro multimodal model      |
| `deepseek-v4-flash`    | DeepSeek V4 Flash    | `deepseek` | `DEEPSEEK_API_KEY`   | `0.2`       | DeepSeek V4 fast/efficient variant    |

### Model Config Structure

Each entry in the `MODELS` dict has this shape:

```python
"model_id": {
    "label": str,            # Human-readable display name
    "provider": str,         # Key into PROVIDER_BASE_URLS
    "env_var": str,          # Environment variable holding the API key
    "temperature": float,    # Default temperature for this model
    "description": str,      # Short description
    "system_prompt": str,    # (optional) System prompt prepended to every request
    "omit_temperature": bool # (optional) If True, skip sending temperature param
}
```

### Temperature Behavior

- Kimi k2.7 (both variants): `1.0` — higher creativity/variability
- All other models: `0.2` — more deterministic, focused output
- Fallback temperature (if `temperature` key is missing from config): `0.2`

---

## API Request Flow

### 1. Client Setup

```python
from openai import OpenAI

# Resolve model config
cfg = MODELS[model_id]
api_key = os.environ[cfg["env_var"]]
base_url = PROVIDER_BASE_URLS[cfg["provider"]]

client = OpenAI(api_key=api_key, base_url=base_url)
```

### 2. Chat Completion Payload

```python
payload = {
    "model": model_id,                        # e.g. "deepseek-v4-pro"
    "messages": [
        {"role": "system", "content": "..."},  # only if system_prompt is set
        {"role": "user", "content": prompt},
    ],
    "stream": True,
    "stream_options": {"include_usage": True},
    "temperature": cfg.get("temperature", 0.2),
}
```

### 3. Streaming Response (SSE)

The `/api/query` endpoint streams Server-Sent Events:

```
data: {"event": "content", "data": "Hello"}   # content delta chunks
data: {"event": "content", "data": " world"}
data: {"event": "done", "data": {             # terminal event
    "tokens": {"prompt": 42, "completion": 128, "total": 170},
    "elapsed": 2.345,
    "estimated": false
}}
data: {"event": "error", "data": "..."}       # on failure
```

Token counting: reads `chunk.usage.prompt_tokens/completion_tokens/total_tokens` from the last chunk. If the provider doesn't return usage, the app falls back to a rough heuristic: `tokens ≈ len(text) // 4`.

---

## API Key Environment Variables

| Env Variable        | Provider   | Models Unlocked                                       |
|---------------------|------------|-------------------------------------------------------|
| `MOONSHOT_API_KEY`  | kimi       | `k3`, `kimi-for-coding`, `kimi-for-coding-highspeed`     |
| `GLM_API_KEY`       | glm        | `GLM-5.2`, `glm-5.2-code`                             |
| `MINIMAX_API_KEY`   | minimax    | `MiniMax-M3`                                          |
| `DASHSCOPE_API_KEY` | qwen       | `qwen3.7-max`, `qwen3.8-max`                          |
| `DEEPSEEK_API_KEY`  | deepseek   | `deepseek-v4-pro`, `deepseek-v4-flash`                |

Store these in a `.env` file (loaded via `python-dotenv`) or as system environment variables.

---

## Dependencies

| Package       | Usage                                    |
|---------------|------------------------------------------|
| `openai`      | Client for all providers (OpenAI SDK)    |
| `flask`       | Web framework                            |
| `python-dotenv` | Load `.env` file                       |

---

## Port & Host

- Default port: `5000` (override with `PORT` env var)
- Binds: `0.0.0.0`
- Runs with `threaded=True` so SSE streaming works alongside other requests
