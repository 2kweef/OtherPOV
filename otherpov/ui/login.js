"use strict";
const form = document.getElementById("login"), box = document.getElementById("password"), bad = document.getElementById("bad");
form.addEventListener("submit", async ev => {
  ev.preventDefault();
  bad.hidden = true;
  const button = form.querySelector("button");
  button.disabled = true;
  let text = "Can't reach the server. Check you're on your home network.";
  try {
    const resp = await fetch("/login", { method: "POST", headers: { "Content-Type": "application/json", "X-OtherPOV": "login" }, body: JSON.stringify({ password: box.value.trim() }) });
    if (resp.ok) { location.replace("/"); return; }
    text = (await resp.json()).error;
  } catch { /* the text above */ }
  bad.textContent = text; bad.hidden = false; button.disabled = false; box.select();
});
