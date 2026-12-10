// Sign-in page (Module 3.13): POST /api/v1/auth/login sets the session cookie.
"use strict";

const form = document.getElementById("login");
const error = document.getElementById("error");
const submit = document.getElementById("submit");

const MESSAGES = {
  invalid_login: "Wrong user name or password.",
  locked_out: "Too many failed sign-ins. Try again in 5 minutes.",
};

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  error.textContent = "";
  const userName = document.getElementById("user_name").value.trim();
  const password = document.getElementById("password").value;
  if (!userName || !password) {
    error.textContent = "Enter your user name and password.";
    return;
  }
  submit.disabled = true;
  try {
    const response = await fetch("/api/v1/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ user_name: userName, password }),
    });
    if (response.ok) {
      const next = new URLSearchParams(location.search).get("next");
      location.href = next && next.startsWith("/") && !next.startsWith("//") ? next : "/";
      return;
    }
    let code = "";
    try { code = (await response.json()).error.code; } catch { /* not JSON */ }
    error.textContent = MESSAGES[code] || `Sign-in failed (${response.status}).`;
  } catch {
    error.textContent = "The server cannot be reached.";
  } finally {
    submit.disabled = false;
  }
});
