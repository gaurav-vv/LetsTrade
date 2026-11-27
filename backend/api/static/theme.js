// Runs in <head> before the page paints, so a saved dark theme never flashes light first.
(function () {
  var t = null;
  try { t = localStorage.getItem("mm-theme"); } catch (e) { /* private mode */ }
  if (t !== "light" && t !== "dark") t = window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  var root = document.documentElement;
  root.dataset.theme = t;
  var m = document.querySelector('meta[name="theme-color"]');
  if (m) m.setAttribute("content", t === "dark" ? "#000000" : "#f4f2ee");
})();

// Phone keyboard open -> add html.kb-open so the bottom bar hides (CSS in ui.css).
// Open = a text field has focus AND the visible height shrank (keyboard took the space).
// On touch screens we hide right away on focus, then re-check once the keyboard has settled.
(function () {
  var root = document.documentElement, base = 0, grace = 0, timer = 0;
  var NOKB = /^(button|checkbox|radio|range|submit|reset|file|color|image|hidden|date|time|datetime-local|month|week)$/i;
  function typing(el) {
    if (!el) return false;
    if (el.isContentEditable || el.tagName === "TEXTAREA") return !el.readOnly;
    return el.tagName === "INPUT" && !el.readOnly && !NOKB.test(el.type || "text");
  }
  function viewH() { return window.visualViewport ? window.visualViewport.height : window.innerHeight; }
  function check() {
    var cur = viewH(), full = Math.max(window.innerHeight, cur);
    if (full > base) base = full;
    var on = typing(document.activeElement) && (cur < base * 0.8 || Date.now() < grace);
    root.classList.toggle("kb-open", on);
  }
  var tapped = 0; // only a real tap gets the instant hide (auto-focus may not open the keyboard)
  document.addEventListener("touchstart", function () { tapped = Date.now(); }, { capture: true, passive: true });
  document.addEventListener("focusin", function (e) {
    if (Date.now() - tapped < 800 && typing(e.target)) { grace = Date.now() + 700; clearTimeout(timer); timer = setTimeout(check, 750); }
    check();
  });
  document.addEventListener("focusout", function () { grace = 0; setTimeout(check, 60); });
  window.addEventListener("resize", check);
  if (window.visualViewport) window.visualViewport.addEventListener("resize", check);
  window.addEventListener("orientationchange", function () { base = 0; setTimeout(check, 400); });
})();
