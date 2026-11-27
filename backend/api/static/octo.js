/* Octo AI: text chat with the app's own data (loaded after simple.js). Paper money only:
   Octo can only PROPOSE a paper order; nothing happens until you tap Confirm. */

const OCTO_KEY = "mm-octo";
const OCTO_KEEP = 40;
const octoLoad = () => { try { const v = JSON.parse(localStorage.getItem(OCTO_KEY) || "[]"); return Array.isArray(v) ? v.filter((m) => m && (m.role === "user" || m.role === "assistant") && typeof m.text === "string") : []; } catch { return []; } };
const octoSave = (msgs) => { try { localStorage.setItem(OCTO_KEY, JSON.stringify(msgs.slice(-OCTO_KEEP))); } catch { /* storage full */ } };
const OCTO_SUGGEST = ["How is my portfolio today?", "NIFTY ka range kya hai aaj?", "How are the AI bots doing?", "Any IPO worth applying for?"];

/* plain text -> paragraphs, "- " bullets and **bold** (built as DOM nodes, never innerHTML) */
function octoRich(text) {
  const out = h("div", { class: "octo-text" });
  let ul = null;
  const inline = (line) => line.split(/(\*\*[^*]+\*\*)/g).filter(Boolean).map((part) => (/^\*\*[^*]+\*\*$/.test(part) ? h("strong", { text: part.slice(2, -2) }) : part));
  for (const raw of String(text).split(/\n/)) {
    const line = raw.trimEnd();
    if (!line.trim()) { ul = null; continue; }
    const b = line.match(/^\s*(?:[-*•]|\d+[.)])\s+(.*)$/);
    if (b) { if (!ul) { ul = h("ul"); out.append(ul); } ul.append(h("li", null, ...inline(b[1]))); }
    else { ul = null; out.append(h("p", null, ...inline(line.replace(/^#+\s*/, "")))); }
  }
  return out;
}

/* ---- speaking: the Android app's own voice (LTSpeech bridge) or the browser's speechSynthesis */
const octoPlain = (t) => String(t).replace(/\*\*/g, "").replace(/^\s*[-*•]\s+/gm, "").replace(/₹/g, "rupees ").replace(/−/g, "minus ").replace(/\n+/g, ". ");
const octoCanSpeak = () => !!(window.LTSpeech || window.speechSynthesis);
function octoStop() {
  try { if (window.LTSpeech) window.LTSpeech.stop(); else if (window.speechSynthesis) speechSynthesis.cancel(); } catch { /* ignore */ }
}
function octoSpeak(text) {
  const t = octoPlain(text).slice(0, 3000);
  if (!t.trim()) return;
  octoStop();
  try {
    if (window.LTSpeech) { window.LTSpeech.speak(t, "en-IN"); return; }
    if (!window.speechSynthesis) return;
    const u = new SpeechSynthesisUtterance(t);
    const vs = speechSynthesis.getVoices();
    u.voice = vs.find((v) => /en[-_]IN/i.test(v.lang)) || vs.find((v) => /hi[-_]IN/i.test(v.lang)) || vs.find((v) => /^en/i.test(v.lang)) || null;
    u.lang = (u.voice && u.voice.lang) || "en-IN";
    u.rate = 1.03;
    speechSynthesis.speak(u);
  } catch { /* no voice on this device */ }
}

async function octoPage(main) {
  main.dataset.nosec = "1";
  let msgs = octoLoad(), busy = false;
  const thread = h("div", { class: "octo-thread", "aria-live": "polite" });
  const input = h("textarea", { class: "octo-in", rows: 1, maxlength: 2000, placeholder: "Ask Octo…", "aria-label": "Message Octo AI", enterkeyhint: "send" });
  const send = h("button", { class: "octo-send", type: "submit", "aria-label": "Send", title: "Send" });
  send.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>';
  const mic = h("button", { class: "octo-mic", type: "button", "aria-label": "Speak to Octo", title: "Speak", onclick: () => toggleMic() });
  mic.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>';
  const form = h("form", { class: "octo-bar", onsubmit: (e) => { e.preventDefault(); ask(input.value); } }, input, mic, send);
  const svgBtn = (label, paths, onclick) => {
    const b = h("button", { class: "icon-btn hdr", type: "button", "aria-label": label, title: label, onclick });
    b.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
    return b;
  };
  let lastVia = null, lastUsage = null;
  const clearBtn = svgBtn("New chat", '<path d="M12 5v14M5 12h14"/>', () => {
    if (!msgs.length) return;
    msgs = []; octoSave(msgs); draw(); toast("New chat started");
  });
  const aboutBtn = svgBtn("About Octo AI", '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>', () => openAbout());
  main.append(appTop("Octo AI", null, { acts: [aboutBtn, clearBtn] }), thread, form);

  let st = null;
  try { st = await api("/api/octo/status", { noCache: true }); } catch (e) { st = { configured: false, error: e.message }; }
  lastUsage = st && st.usage;

  function openAbout() {
    const u = lastUsage || {};
    const close = () => { ov.classList.add("closing"); setTimeout(() => ov.remove(), 180); document.removeEventListener("keydown", onKey); };
    const onKey = (e) => { if (e.key === "Escape") close(); };
    const li = (t) => h("li", { text: t });
    const dlg = h("div", { class: "modal octo-about", role: "dialog", "aria-modal": "true", "aria-label": "About Octo AI" },
      h("div", { class: "row between" }, h("div", { class: "row", style: { gap: "12px" } }, h("div", { class: "octo-mark sm", "aria-hidden": "true" }),
        h("div", null, h("h2", { style: { margin: 0 }, text: "Octo AI" }), h("div", { class: "tiny muted", text: "Your market assistant inside LetsTrade" }))),
        h("button", { type: "button", class: "icon-btn", "aria-label": "Close", text: "✕", onclick: close })),
      h("div", { class: "v-lbl", text: "What Octo reads" }),
      h("ul", { class: "small" }, li("The full LetsTrade manual: every screen, button, bot and test"), li("Live app data with each question: your paper account, the AI's bots, prices, tested ranges, warnings, IPOs and alerts")),
      h("div", { class: "v-lbl", text: "How it answers" }),
      h("ul", { class: "small" }, li("Only the app's numbers, never guesses from the internet"), li("Says \"practice only\" for anything untested and never promises profit"),
        li("English, Hindi or Hinglish")),
      h("div", { class: "v-lbl", text: "Paper trades" }),
      h("ul", { class: "small" }, li("Octo can suggest a paper order or an exit"), li("Nothing happens until you tap Confirm"), li("It can't open new option or futures trades, only exit ones you hold")),
      h("div", { class: "v-lbl", text: "Privacy" }),
      h("p", { class: "small", style: { margin: 0 }, text: "Only paper-trade and market numbers are sent to the AI. Never your PAN, passwords, PIN or broker keys." }),
      h("div", { class: "octo-usage" },
        h("div", null, h("div", { class: "v-lbl", text: "Today" }), h("div", { class: "strong num", text: `${num(u.requests || 0, 0)} of ~${num(u.free_hint || 0, 0)} free` })),
        h("div", null, h("div", { class: "v-lbl", text: "Model" }), h("div", { class: "strong", text: lastVia || (st && st.providers && st.providers[0]) || "–" }))),
      h("p", { class: "tiny muted", style: { margin: 0 }, text: "Tap + at the top to start a new chat. Chats stay on this phone only." }));
    const ov = h("div", { class: "modal-backdrop", onclick: (e) => { if (e.target === ov) close(); } }, dlg);
    document.body.append(ov);
    document.addEventListener("keydown", onKey);
  }

  const bubble = (m) => {
    if (m.role === "user") return h("div", { class: "msg me" }, h("div", { class: "octo-text" }, h("p", { text: m.text })));
    const box = h("div", { class: "msg bot" }, h("div", { class: "octo-name" }, "Octo",
      octoCanSpeak() ? h("button", { type: "button", class: "octo-say", "aria-label": "Read aloud", title: "Read aloud", text: "▶", onclick: () => octoSpeak(m.text) }) : null), octoRich(m.text));
    if (m.proposal && !m.done) box.append(proposalCard(m));
    if (m.done) box.append(h("p", { class: "tiny muted", text: m.done }));
    return box;
  };
  const proposalCard = (m) => {
    const p = m.proposal;
    const go = h("button", { class: "btn primary sm", type: "button", text: "Confirm paper order" });
    const no = h("button", { class: "btn ghost sm", type: "button", text: "Cancel" });
    const box = h("div", { class: "octo-prop" }, h("div", { class: "v-lbl", text: "Paper order · needs your OK" }), h("div", { class: "strong small", text: p.text }), h("div", { class: "row", style: { gap: "8px", marginTop: "8px" } }, no, go));
    no.onclick = () => { m.done = "Cancelled. Nothing was placed."; octoSave(msgs); draw(); };
    go.onclick = async () => {
      go.disabled = no.disabled = true; go.textContent = "Placing…";
      const { text, ...order } = p;
      try {
        const r = await api("/api/papertrade/order", { method: "POST", body: JSON.stringify({ ...order, order_type: "MARKET" }) });
        m.done = r.status === "filled" ? `Done: ${p.side} ${r.qty} ${p.label || p.symbol} at ${inr(r.price)} (paper).` : `Order placed (${r.status}). See Portfolio › Orders.`;
        toast(m.done);
      } catch (e) { m.done = "Not placed: " + e.message; toast(e.message, true); }
      octoSave(msgs); draw();
    };
    return box;
  };
  const draw = () => {
    const kids = msgs.map(bubble);
    if (!st || !st.configured) kids.unshift(setupCard());
    else if (!msgs.length) kids.push(welcome());
    thread.replaceChildren(...kids);
  };
  const welcome = () => h("div", { class: "octo-hello" },
    h("div", { class: "octo-mark", "aria-hidden": "true" }), h("h2", { text: "Hi, I'm Octo" }),
    h("p", { class: "small muted", text: "Ask about your trades, the market or the app." }),
    h("div", { class: "octo-chips" }, ...OCTO_SUGGEST.map((q) => h("button", { type: "button", class: "chip", text: q, onclick: () => ask(q) }))));
  const setupCard = () => h("div", { class: "glass card octo-setup" },
    h("div", { class: "v-lbl", text: "One-time setup" }), h("h2", { style: { margin: "4px 0 8px" }, text: "Octo needs a free AI key" }),
    h("p", { class: "small", text: st && st.error ? st.error : "Create a free key (no card needed), then add it to the server's .env file:" }),
    h("ul", { class: "small" }, h("li", { text: "Google AI Studio (aistudio.google.com) → Get API key → add GEMINI_API_KEY=..." }),
      h("li", { text: "Optional backup: console.groq.com → API Keys → add GROQ_API_KEY=..." })),
    h("p", { class: "tiny muted", text: "Octo picks the key up automatically; no restart needed." }));
  const scrollEnd = () => requestAnimationFrame(() => window.scrollTo({ top: document.body.scrollHeight, behavior: "smooth" }));

  async function ask(q, spoken = false) {
    q = String(q || "").trim();
    if (!q || busy) return;
    if (!st || !st.configured) { toast("Add the free AI key first", true); return; }
    busy = true; send.disabled = true; input.value = ""; fit();
    const history = msgs.slice(-10).map((m) => ({ role: m.role, text: m.text }));
    msgs.push({ role: "user", text: q }); octoSave(msgs); draw();
    const typing = h("div", { class: "msg bot typing" }, h("div", { class: "octo-name", text: "Octo" }), h("div", { class: "dots", "aria-label": "Octo is thinking" }, h("i"), h("i"), h("i")));
    thread.append(typing); scrollEnd();
    try {
      const r = await api("/api/octo/chat", { method: "POST", body: JSON.stringify({ message: q, history, watch: wlGet().slice(0, 20) }) });
      msgs.push({ role: "assistant", text: r.reply || "(no answer)", proposal: r.proposal || null, via: r.provider });
      lastVia = r.provider; lastUsage = r.usage || lastUsage;
      if (spoken) octoSpeak(r.reply || "");
    } catch (e) {
      msgs.push({ role: "assistant", text: "Sorry, I couldn't answer: " + e.message });
    }
    octoSave(msgs); busy = false; send.disabled = false; draw(); scrollEnd();
  }
  const fit = () => { input.style.height = "auto"; input.style.height = Math.min(140, input.scrollHeight) + "px"; };

  // ---- voice: tap the mic, speak, tap again (or stop after 60 s); the answer is read aloud
  let rec = null, chunks = [], recTimer = 0, cancelled = false;
  // a short note in the chat with one action button (used for microphone permission help)
  const note = (text, label, action) => {
    thread.querySelectorAll(".octo-micnote").forEach((x) => x.remove());
    thread.append(h("div", { class: "msg bot octo-micnote" }, h("div", { class: "octo-name", text: "Octo" }), h("div", { class: "small", text }),
      label ? h("button", { type: "button", class: "btn sm", style: { marginTop: "8px" }, text: label, onclick: action }) : null));
    scrollEnd();
  };
  const inApp = /LetsTradeApp/.test(navigator.userAgent);
  const B = window.LTSpeech;
  const appMic = !!(B && typeof B.micState === "function");  // app v1.3+: asks Android for the microphone itself
  const getApp = () => window.open("/static/LetsTrade.apk", "_blank");  // opens in the phone's browser to download
  const blockedHelp = () => (appMic
    ? note("The microphone is turned off for LetsTrade. Open the app settings, tap Permissions › Microphone › Allow, then come back and tap the mic.", "Open app settings", () => B.openSettings())
    : note("The microphone is blocked for this site. Tap the lock icon next to the address, open Permissions › Microphone › Allow, then reload."));
  // ask before recording: Android's own prompt in the app, the browser's prompt otherwise
  async function micReady() {
    if (inApp && !appMic) {
      note("Voice needs the new LetsTrade app (version 1.3), which asks for the microphone. Install it over the old one: your login and data stay.", "Download the new app", getApp);
      return false;
    }
    if (appMic) {
      let s = B.micState();
      if (s === "granted") return true;
      if (s === "blocked") { blockedHelp(); return false; }
      s = await new Promise((res) => { window.ltMicResult = res; B.askMic(); setTimeout(() => res("timeout"), 120000); });
      window.ltMicResult = null;
      if (s === "granted") return true;
      if (s === "blocked") blockedHelp(); else note("Octo needs the microphone to hear you. Tap the mic again and choose Allow.");
      return false;
    }
    try {
      const p = await navigator.permissions.query({ name: "microphone" });
      if (p.state === "denied") { blockedHelp(); return false; }
    } catch { /* this browser can't tell in advance; getUserMedia will ask */ }
    return true;
  }
  async function toggleMic() {
    if (rec) { rec.stop(); return; }
    if (busy) return;
    if (!st || !st.configured) { toast("Add the free AI key first", true); return; }
    if (!navigator.mediaDevices || !window.MediaRecorder) {
      if (inApp) note("Voice needs the new LetsTrade app (version 1.3).", "Download the new app", getApp);
      else toast("Voice isn't supported in this browser. Use Chrome.", true);
      return;
    }
    if (!(await micReady())) return;
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }); }
    catch (e) {
      const n = e && e.name;
      if (n === "NotAllowedError" || n === "SecurityError") blockedHelp();
      else if (n === "NotFoundError") note("No microphone was found on this device.");
      else if (n === "NotReadableError") note("The microphone is busy in another app (a call or recorder). Close it and try again.");
      else note("Couldn't start the microphone: " + (e && e.message ? e.message : n || "unknown error"));
      return;
    }
    thread.querySelectorAll(".octo-micnote").forEach((x) => x.remove());
    octoStop();
    const type = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"].find((t) => MediaRecorder.isTypeSupported(t)) || "";
    rec = new MediaRecorder(stream, type ? { mimeType: type, audioBitsPerSecond: 32000 } : undefined);
    chunks = [];
    rec.ondataavailable = (e) => { if (e.data && e.data.size) chunks.push(e.data); };
    rec.onstop = async () => {
      clearTimeout(recTimer);
      stream.getTracks().forEach((t) => t.stop());
      const mime = (rec.mimeType || type || "audio/webm");
      rec = null; mic.classList.remove("on"); input.placeholder = "Ask Octo…";
      if (cancelled) { cancelled = false; return; }
      const blob = new Blob(chunks, { type: mime });
      if (blob.size < 2000) { toast("Didn't hear anything. Tap the mic and speak.", true); return; }
      input.placeholder = "Understanding…"; mic.disabled = true;
      try {
        const r = await fetch("/api/octo/hear", { method: "POST", headers: { "Content-Type": mime, "X-MarketMind": "1" }, body: blob });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.detail || r.status);
        if (!d.text) { toast("Couldn't catch that. Try again.", true); return; }
        ask(d.text, true);
      } catch (e) { toast("Voice: " + e.message, true); }
      finally { mic.disabled = false; input.placeholder = "Ask Octo…"; }
    };
    rec.start();
    mic.classList.add("on"); input.placeholder = "Listening… tap mic to stop";
    recTimer = setTimeout(() => rec && rec.stop(), 60000);
  }
  const offVoice = () => { if (!location.hash.startsWith("#/octo")) { if (rec) { cancelled = true; rec.stop(); } octoStop(); window.removeEventListener("hashchange", offVoice); } };
  window.addEventListener("hashchange", offVoice);
  input.addEventListener("input", fit);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); ask(input.value); } });
  document.body.classList.add("octo-on");
  const off = () => { if (!location.hash.startsWith("#/octo")) { document.body.classList.remove("octo-on"); window.removeEventListener("hashchange", off); } };
  window.addEventListener("hashchange", off);
  draw(); scrollEnd();
}
ROUTES.octo = ["octo", octoPage];
