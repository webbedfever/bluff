/* Bluff — daily login credits on the homepage.
 *
 * Nothing is claimed automatically. The person presses the button, the server
 * makes the claim (one per 20 hours, timed by the server's own clock), and the
 * countdown afterwards is worked out from the server's claim time, so changing
 * the device clock can't bring the button back early.
 */
(function () {
  "use strict";

  const root = document.getElementById("dailyClaim");
  if (!root || !window.BluffAuth) return;

  const auth = window.BluffAuth;
  let mode = "";          // "", "ready", "claiming", "opening", "wait"
  let timer = null;
  let rechecking = false;

  const GIFT = `
    <svg class="gift" viewBox="0 0 48 48" aria-hidden="true">
      <g class="gift__box">
        <rect x="9" y="22" width="30" height="20" rx="2.5"/>
        <path d="M24 22v20"/>
      </g>
      <g class="gift__lid">
        <rect x="6.5" y="15" width="35" height="8" rx="2"/>
        <path d="M24 15v8"/>
        <path class="gift__bow" d="M24 15c-3-.2-8.5-1.6-8.5-5.1 0-3 4.4-3.8 8.5 5.1 4.1-8.9 8.5-8.1 8.5-5.1 0 3.5-5.5 4.9-8.5 5.1z"/>
      </g>
    </svg>`;

  function pad(n) { return String(n).padStart(2, "0"); }

  function remainingMs(user) {
    const at = user && user.daily_reward && user.daily_reward.available_at;
    if (!at) return 0;
    return Math.max(0, Date.parse(at) - auth.now());
  }

  function formatLeft(ms) {
    const total = Math.ceil(ms / 1000);
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const sec = total % 60;
    return `${pad(h)}:${pad(m)}:${pad(sec)}`;
  }

  function stopTimer() {
    clearInterval(timer);
    timer = null;
  }

  function render() {
    const user = auth.user;
    // Signed-out and unverified visitors don't see it (the verify banner covers the second case).
    if (!user || !user.verified) {
      root.hidden = true;
      mode = "";
      stopTimer();
      return;
    }
    if (mode === "claiming" || mode === "opening" || mode === "closing") return;

    root.hidden = false;
    const amount = user.daily_reward.amount;
    const ready = user.daily_reward.available && remainingMs(user) === 0;

    if (ready) {
      if (mode !== "ready") {
        stopTimer();
        mode = "ready";
        root.className = "daily is-ready";
        root.innerHTML = `
          <span class="daily__text" aria-hidden="true"><b data-daily-status>Daily credits</b><small>Tap the gift · +${amount}</small></span>
          <button class="daily__gift daily__gift--btn" type="button" data-daily-claim
            aria-label="Claim Daily Login Credits: ${amount} credits" title="Claim Daily Login Credits (+${amount})">
            ${GIFT}
          </button>`;
      }
      return;
    }

    if (mode !== "wait") {
      mode = "wait";
      root.className = "daily is-waiting";
      root.innerHTML = `
        <span class="daily__text"><small>Next +${amount} in</small><time class="daily__clock" data-daily-clock>--:--:--</time></span>
        <span class="daily__gift daily__gift--open" title="Claimed. The gift closes again when the next one is ready.">${GIFT}</span>`;
      stopTimer();
      timer = setInterval(tick, 1000);
    }
    tick();
  }

  function tick() {
    const user = auth.user;
    if (!user) return;
    const left = remainingMs(user);
    const clock = root.querySelector("[data-daily-clock]");
    const meter = root.querySelector("[data-daily-meter]");
    if (clock) {
      clock.textContent = formatLeft(left);
      clock.setAttribute("datetime", user.daily_reward.available_at || "");
    }
    if (meter) {
      const cooldown = 20 * 3600 * 1000;
      meter.style.width = `${Math.min(100, Math.max(0, (1 - left / cooldown) * 100)).toFixed(2)}%`;
    }
    if (left === 0 && !rechecking) {
      // Time's up: ask the server rather than trusting this device's clock.
      rechecking = true;
      stopTimer();
      mode = "closing";   // hold the open gift on screen while the server confirms
      auth.refresh().finally(() => {
        rechecking = false;
        const fresh = auth.user;
        // If the server still says "not yet" (clock drift), check again shortly.
        if (fresh && fresh.verified && !fresh.daily_reward.available) { mode = ""; setTimeout(render, 3000); return; }
        // Ready again: the lid swings shut, then the claim button appears.
        root.classList.add("is-closing");
        setTimeout(() => { root.classList.remove("is-closing"); mode = ""; render(); }, 650);
      });
    }
  }

  function floatPlus(target, amount, extraClass) {
    if (!target) return;
    const plus = document.createElement("span");
    plus.className = `daily-plus ${extraClass || ""}`;
    plus.textContent = `+${amount}`;
    target.appendChild(plus);
    setTimeout(() => plus.remove(), 1900);
  }

  async function claim() {
    if (mode !== "ready") return;
    const button = root.querySelector("[data-daily-claim]");
    mode = "claiming";
    root.classList.add("is-claiming");
    if (button) button.disabled = true;
    const status = root.querySelector("[data-daily-status]");
    if (status) status.textContent = "Opening…";

    const result = await auth.claimDaily({ quiet: true });

    if (!result) {
      // Already claimed elsewhere (another tab or device) or a network error.
      mode = "";
      root.classList.remove("is-claiming");
      render();
      return;
    }

    const amount = result.transaction.amount;
    mode = "opening";
    root.classList.remove("is-claiming");
    root.classList.add("is-opening");
    if (status) status.textContent = `+${amount} credits!`;

    const sparks = document.createElement("span");
    sparks.className = "daily__sparks";
    sparks.setAttribute("aria-hidden", "true");
    sparks.innerHTML = "<i></i>".repeat(8);
    root.querySelector(".daily__gift").appendChild(sparks);

    floatPlus(root.querySelector(".daily__gift"), amount, "daily-plus--gift");
    const chip = document.getElementById("creditChip");
    if (chip && !chip.hidden) {
      chip.classList.add("credit-chip--bump");
      floatPlus(chip, amount, "daily-plus--chip");
      setTimeout(() => chip.classList.remove("credit-chip--bump"), 900);
    }

    const announce = document.createElement("span");
    announce.className = "visually-hidden";
    announce.textContent = `${amount} credits added to your balance.`;
    root.appendChild(announce);

    setTimeout(() => {
      mode = "";
      render();
    }, 1900);
  }

  root.addEventListener("click", (e) => {
    if (e.target.closest("[data-daily-claim]")) claim();
  });

  window.addEventListener("bluff:auth", render);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) render(); });
  render();
})();
