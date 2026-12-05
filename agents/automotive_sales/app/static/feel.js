"use strict";

// Feel: haptics, press feedback and small motion touches shared by every screen.
// Android (Chrome) vibrates through navigator.vibrate. iPhone Safari has no vibrate API, but since
// iOS 18 tapping a native switch control gives a system haptic tick, so a hidden switch is clicked instead.
const feel = (() => {
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const canVibrate = typeof navigator.vibrate === "function";
  const isIOS = /iP(hone|ad|od)/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  let iosSwitch = null;

  const PATTERNS = {
    tap: [8],
    select: [12],
    success: [14, 70, 22],
    warning: [24, 80, 24],
    error: [30, 60, 30, 60, 30],
  };
  const IOS_TICKS = { tap: 1, select: 1, success: 2, warning: 2, error: 3 };

  function iosTick() {
    if (!iosSwitch) {
      const label = document.createElement("label");
      label.className = "haptic-proxy";
      label.setAttribute("aria-hidden", "true");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.setAttribute("switch", "");
      input.tabIndex = -1;
      label.append(input);
      document.body.append(label);
      iosSwitch = label;
    }
    iosSwitch.click();
  }

  function haptic(kind = "tap") {
    try {
      if (canVibrate) navigator.vibrate(PATTERNS[kind] || PATTERNS.tap);
      else if (isIOS) {
        const ticks = IOS_TICKS[kind] || 1;
        for (let i = 0; i < ticks; i++) setTimeout(iosTick, i * 90);
      }
    } catch { /* haptics are a nicety, never an error */ }
  }

  // Briefly mark the last pressed control (e.g. "Copy" glows green when the copy worked).
  let lastPressed = null;
  function confirmPress(kind) {
    const el = lastPressed;
    if (!el || !el.isConnected) return;
    el.classList.remove("did-ok", "did-fail");
    void el.offsetWidth; // restart the animation
    el.classList.add(kind === "error" ? "did-fail" : "did-ok");
    setTimeout(() => el.classList.remove("did-ok", "did-fail"), 700);
  }

  function shake(el) {
    if (!el || reduceMotion.matches) return;
    el.classList.remove("shake");
    void el.offsetWidth;
    el.classList.add("shake");
  }

  const PRESSABLE = "button, a, .drop, select, summary, [role=button], input[type=checkbox], .edit-toggle";

  function init() {
    // An empty touchstart listener makes :active press states work on iOS.
    document.addEventListener("touchstart", () => {}, { passive: true });

    document.addEventListener("pointerdown", (event) => {
      const el = event.target.closest(PRESSABLE);
      if (!el || el.disabled || el.getAttribute("aria-disabled") === "true") return;
      lastPressed = el;
      if (canVibrate && event.pointerType !== "mouse") haptic("tap");
    }, { passive: true });

    // iOS haptics need a real click, so they fire on release, which is also when native iOS controls tick.
    document.addEventListener("click", (event) => {
      if (!isIOS || !event.isTrusted) return;
      const el = event.target.closest(PRESSABLE);
      if (!el || el.disabled || el.closest(".haptic-proxy")) return;
      haptic(el.matches(".danger, .icon-delete") ? "warning" : "tap");
    }, true);

    // Selection changes get a lighter "select" tick.
    document.addEventListener("change", (event) => {
      if (event.target.matches("select, input[type=checkbox], input[type=file]") && canVibrate) haptic("select");
    });

    // Highlight the tab for the current screen.
    const syncTabs = () => {
      const hash = location.hash || "#/";
      const tab = hash.startsWith("#/videos") ? "videos" : hash === "#/calculator" ? "calculator" : hash === "#/stats" ? "stats" : "ads";
      for (const link of document.querySelectorAll(".tab")) {
        const on = link.dataset.tab === tab;
        link.classList.toggle("active", on);
        if (on) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
      }
    };
    window.addEventListener("hashchange", syncTabs);
    syncTabs();

    // Header gets its glass shadow once the page scrolls.
    const bar = document.querySelector(".bar");
    const onScroll = () => bar && bar.classList.toggle("scrolled", window.scrollY > 4);
    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();
  }

  document.addEventListener("DOMContentLoaded", init);
  return { haptic, confirmPress, shake, get reduceMotion() { return reduceMotion.matches; } };
})();
window.feel = feel;
