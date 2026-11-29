# SAPHIR web demo (LLM-assisted variant)

This is a copy of `../webdemo` with:

- A **SAPHIR skill** hint shown in the UI (switch from English to structured encrypted SAPHIR tasks after AI intent).
- An **AI model / mode** label in the UI.
- Optional LLM text hook via `window.SAPHIR_LLM_ENDPOINT` (see `llm.js`). If not set, it uses scripted fallback lines.

Run the same way as the main web demo (from repo root):

```bash
python -m saphir.webdemo
```

Then open the served page under this folder (or copy files to your server). The main launcher serves `src/saphir/webdemo`; for this variant you can serve `src/saphir/webdemo_llm` similarly (e.g. a quick static server in that dir) or adjust the launcher later.

Notes:
- Transport/crypto/attacks are the same as the base web demo (ggwave + WebCrypto). “LLM-assisted” here means optional LLM-generated English lines via the hook; core protocol is unchanged.
