"use strict";
document.getElementById("login").addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = document.getElementById("msg");
  msg.hidden = true;
  try {
    const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key: document.getElementById("key").value }) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || "Sign-in failed");
    location.replace("/#/check");
  } catch (err) {
    msg.textContent = err.message; msg.hidden = false;
    document.getElementById("key").select();
  }
});
