#!/usr/bin/env bash
# Start the Hugging Face speech-to-speech Realtime server on CPU.
#   STT=faster-whisper|parakeet-tdt   LLM=<HF model id>   extra flags are passed through.
set -euo pipefail

STT="${STT:-faster-whisper}"
LLM="${LLM:-Qwen/Qwen2.5-0.5B-Instruct}"
PROMPT="You are a concise, friendly voice assistant. Reply in one or two short sentences unless the user asks for a story."

case "$STT" in
  faster-whisper)
    stt_args=(--stt faster-whisper --faster_whisper_stt_model_name small.en
              --faster_whisper_stt_device cpu --faster_whisper_stt_compute_type int8) ;;
  parakeet-tdt)
    stt_args=(--stt parakeet-tdt) ;;
  *)
    stt_args=(--stt "$STT") ;;
esac

exec speech-to-speech serve "${stt_args[@]}" \
  --llm_backend transformers --model_name "$LLM" --llm_torch_dtype float32 \
  --device cpu --llm_gen_max_new_tokens 160 \
  --tts kokoro \
  --init_chat_prompt "$PROMPT" "$@"
