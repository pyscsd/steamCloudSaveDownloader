import { element } from "./dom.js";

const form = element<HTMLFormElement>("form");
const password = element<HTMLInputElement>("#web-password");
const confirm = form.querySelector<HTMLInputElement>("#web-confirm-password");
const status = element("#web-auth-status");
const submit = element<HTMLButtonElement>('button[type="submit"]', form);

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (submit.disabled) return;
  if (confirm && confirm.value !== password.value) {
    status.textContent = "The passwords do not match.";
    confirm.focus();
    return;
  }
  const body = JSON.stringify({ password: password.value });
  password.value = "";
  if (confirm) confirm.value = "";
  submit.disabled = true;
  status.textContent = confirm ? "Saving the web password…" : "Signing in…";
  try {
    const response = await fetch(location.pathname, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
      cache: "no-store",
    });
    if (response.ok) {
      location.replace(`./${location.hash}`);
      return;
    }
    const result: { detail?: string } = await response.json();
    status.textContent = result.detail || "Could not sign in.";
  } catch {
    status.textContent = "Could not sign in. Check the connection and try again.";
  } finally {
    submit.disabled = false;
  }
});
