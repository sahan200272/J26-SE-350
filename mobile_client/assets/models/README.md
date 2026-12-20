# Bundled models

| File | Model | Licence | Source | Bytes | SHA-256 |
|---|---|---|---|---:|---|
| `silero_vad_v6.onnx` | Silero VAD v6 (neural VAD, M6) | MIT (Silero VAD, snakers4/silero-vad) | Copied from the faster-whisper 1.2.1 package (MIT), `faster_whisper/assets/`, already installed in the PC environment; nothing downloaded | 1,245,151 | `4cbf549b8326f60f80f2536d9eefeb450a9abe83365a098031c89719f1be17d2` |

The PC pipeline (`hub_speech_pipeline/vad/silero.py`) pins the same file, so phone and PC
decisions can be compared frame by frame. The app loads it from the APK only; it is never
downloaded.
