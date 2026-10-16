# Ollama integration feasibility

Checked official documentation on 2026-10-14. This is a feasibility note; no application behavior was changed.

Upstream llmfit already detects installed Ollama models and pulls models from its TUI. It connects to localhost:11434 by default and supports remote instances through OLLAMA_HOST. Its catalog maps Hugging Face names to Ollama tags. Adding dashboard controls therefore builds on existing upstream support rather than adding a new fit-analysis backend. [llmfit providers](https://github.com/AlexsJones/llmfit/blob/main/docs/providers.md)

The upstream REST model response documents `installed` and `ollama_name` (the pull tag when derivable). Installed status can refer to any supported local provider; it should not automatically be labeled Ollama-specific. Availability depends on the llmfit version used by this project. [llmfit REST API](https://github.com/AlexsJones/llmfit/blob/main/API.md)

| Dashboard capability | Official Ollama interface |
| --- | --- |
| Installed model list | `GET /api/tags`: names, disk size, digest, family, parameter size and quantization. [List models](https://docs.ollama.com/api/tags) |
| Pull selected model | `POST /api/pull`; upstream llmfit already uses it and displays live download progress. [Provider integration](https://github.com/AlexsJones/llmfit/blob/main/docs/providers.md) |
| Optional chat/test prompt | `POST /api/chat` with model and messages; streaming defaults to true. Final response includes token counts and timing suitable for observed generation speed. [Chat API](https://docs.ollama.com/api/chat) |
| Running model status | `GET /api/ps`: loaded models, memory size, VRAM allocation and context length. [Running models](https://docs.ollama.com/api/ps) |
| Model metadata | `POST /api/show`: model details and capabilities. [Model details](https://docs.ollama.com/api-reference/show-model-details) |

Ollama streaming uses newline-delimited JSON. A dashboard progress/chat handler must decode complete JSON lines across network chunks rather than treating each received chunk as a complete response. [Streaming](https://docs.ollama.com/api/streaming)

Ollama binds to 127.0.0.1:11434 by default. Additional browser origins require OLLAMA_ORIGINS. Recommendation/inference: for a locally running webapp, use its existing backend as the Ollama proxy to avoid browser CORS configuration; localhost then refers to the backend machine. A hosted backend cannot reach a visitor's localhost Ollama without a separate connection mechanism. [Ollama FAQ](https://docs.ollama.com/faq)

Limit/inference: `/api/tags` reports disk size and `/api/ps` reports loaded model allocation, not a complete host hardware inventory. Retain llmfit's hardware analysis and treat installed/running status as separate from predicted fit. For remote Ollama, analyze the machine that actually runs Ollama. Pull tags must also be checked against the intended quantization; a default Ollama tag need not match llmfit's best-quant recommendation. [List models](https://docs.ollama.com/api/tags), [Running models](https://docs.ollama.com/api/ps), [llmfit REST API](https://github.com/AlexsJones/llmfit/blob/main/API.md)
