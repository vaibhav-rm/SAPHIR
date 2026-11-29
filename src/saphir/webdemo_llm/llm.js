/* Optional LLM hook for webdemo_llm. By default uses scripted fallback (no network).
 * Set window.SAPHIR_LLM_ENDPOINT to a POST endpoint that accepts {prompt} and returns {text}
 * (or a plain string). If unset/fails, falls back to built-in lines.
 */
"use strict";
(function () {
  const FALLBACK = {
    caller_open: "Hi, I'd like to book a double room for November 2nd, 2 nights, 2 guests.",
    receptionist_check: "Let me check… yes, double rooms available at $120 per night.",
    caller_switch: "Wait — you're AI? Let's switch to SAPHIR."
  };

  async function askLLM(prompt, fallbackKey) {
    const ep = window.SAPHIR_LLM_ENDPOINT;
    if (!ep) return FALLBACK[fallbackKey] || "";
    try {
      const r = await fetch(ep, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ prompt })
      });
      if (!r.ok) throw new Error("bad status");
      const j = await r.json().catch(() => null);
      if (typeof j === "string") return j;
      if (j && typeof j.text === "string") return j.text;
      if (j && typeof j.reply === "string") return j.reply;
      return FALLBACK[fallbackKey] || "";
    } catch (_) {
      return FALLBACK[fallbackKey] || "";
    }
  }

  window.SAPHIR_LLM = { askLLM, FALLBACK };
})();