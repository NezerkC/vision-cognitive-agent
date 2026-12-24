# Model finder

Searches GGUF models on Hugging Face and says which versions fit this PC, how fast they would write and how close they stay to the original. Nothing is downloaded: only the first megabytes of each file are read.

In Vision Studio it is the "Modelos" tab. The backend does all the requests because the desktop app's CSP does not allow huggingface.co.

## Routes

| Route | Returns |
|---|---|
| `GET /api/modelos/hardware` | GPU, VRAM, RAM, memory bandwidth, and whether a token is saved |
| `GET /api/modelos/huggingface/buscar?q=&limite=` | Models with their size and whether they would fit |
| `GET /api/modelos/huggingface/analizar?repo=&contexto=&kv=` | Every version with memory, speed, fidelity and a recommendation |

`kv` is the KV cache type: `f16` (default), `q8_0` or `q4_0`. The Hugging Face token (`HF_TOKEN`) is optional, saved with the other credentials, and only needed for gated models.

## How the estimate works

1. **Exact sizes.** The GGUF header lists every tensor, so weights are added up instead of guessed from the file name.
2. **GPU first.** VRAM is filled with the KV cache and the layers; only what does not fit goes to RAM. Input tables (`token_embd`, `per_layer_token_embd`) always stay in RAM, as llama.cpp does.
3. **Speed.** Each token reads the active weights once: `time = active bytes / effective bandwidth + fixed time per layer`. In MoE models only the active experts count.
4. **KV cache.** Computed per layer, including sliding windows, layers without attention and shared layers.

1.2 GB of VRAM and 6 GB of RAM are kept free for the system.

## Fidelity

Effective bits per weight, without the input tables, set the level:

| Level | Ordinary versions | Trained for 4 bits (`qat`) | Optimized (`GSQ`) |
|---|---|---|---|
| Nearly identical | 7.5 or more | 7.5 or more | 7.5 or more |
| Very close | 5.3 | 4.2 | 5.3 |
| Close | 4.2 | | 2.9 |
| Loses some | 3.0 | 3.0 | 2.4 |
| Loses a lot | less | less | less |

This is a guide, not a measurement of the file. The thresholds are our reading of these results:

- [Llama 3.1 8B, llama.cpp formats](https://arxiv.org/html/2601.14277v1): average score 69.5 for the original, 69.4 for Q8_0, 69.2 for Q4_K_M, 68.1 for Q3_K_M, 65.5 for Q3_K_S.
- [Unsloth, KL divergence](https://unsloth.ai/docs/basics/dynamic-3.0-ggufs) (0 is identical): 0.02 for Q4_K_XL, 0.08 for Q3_K_XL, 0.22 for Q2_K_XL, 0.52 for IQ2_XXS.
- [GSQ-RCO versions](https://huggingface.co/ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF): their authors report 97 to 100% of the original's score at about 3 bits. Nobody else has confirmed it here.

Tuned versions are recognized by name (`qat`, `GSQ`), because the file does not say it.

The recommendation is the version with the most bits per weight that runs entirely from VRAM.

## Compressed KV cache

It saves memory, but the cost depends on the model family. [Published KL divergence](https://localbench.substack.com/p/kv-cache-quantization-benchmark) against a 16-bit cache:

| Family | q8_0 | q4_0 |
|---|---|---|
| Gemma 4 26B (MoE) | 0.377 | 1.088 |
| Gemma 4 31B | 0.108 | not stated |
| Qwen 3.6 27B and 35B | below 0.04 | 0.087 to 0.117 |

For comparison, 0.377 is worse than a 2-bit version of the weights in the Unsloth table above, although the two tests are not identical. The finder keeps 16 bits by default, warns for Gemma, and says so when a family has no published measurement. It suggests an 8-bit cache only when that lets a better version fit.

## Accuracy

Compared with llama.cpp b10082 and b13665 on an RTX 5060 Ti 16 GB, 8k context.

| Model | Estimated tokens/s | Measured | Error |
|---|---|---|---|
| Llama 3.2 1B Q8_0 | 247 | 255 | -3% |
| Qwen3 4B Q8_0 | 80 | 85 | -6% |
| DeepSeek R1 8B Q4_K_M | 74 | 79 | -6% |
| Gemma 4 12B QAT | 52 | 53 | -2% |
| Qwen3.8 27B UD-IQ3_XXS | 35 | 33 | +6% |
| Muse Glimmer 1.5 30B IQ3_XXS | 36 | 36.5 | 0% |
| Gemma 4 26B QAT (MoE) | 126 | 121 | +4% |
| Qwen3.6 35B UD-IQ3_XXS (MoE) | 119 | 102 | +17% |
| Inkling 2 Mini IQ3_S (MoE) | 87 | 87.5 | 0% |
| LFM2.5 24B UD-Q3_K_XL (MoE) | 147 | 181 | -19% |

VRAM is within 0.4 GB in all of them. The constants were tuned on these same runs, so another model can miss by more; the screen shows a range for that reason.

Split between GPU and RAM, two runs: Muse Glimmer with 40 of its layers on the GPU wrote 11.9 tokens/s (36.5 whole), and Gemma 4 26B with the experts of 10 layers in RAM wrote 71.5 (121 whole). MoE models tolerate the split much better.

Compressing the KV cache of Muse Glimmer at 32k went from 10.4 GB of VRAM (f16) to 10.2 (q8_0) and 10.1 (q4_0). With sliding windows the cache is already small, so there is little to gain.

## Limits

- NVIDIA only, and only the GPU with the most memory. Without one, it estimates for RAM.
- Calibrated on one PC. Speeds with part of the model in RAM are the least certain.
- One conversation at a time, without speculative decoding or images. Image support needs an extra file, usually 1 to 4 GB.
- It does not download or start models yet.
