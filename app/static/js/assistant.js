// Pages that wait for the AI (the assistant and the budget review).
// Every form works without JavaScript; this only adds feedback.

// A form with data-busy-label shows that it is working, and can't be sent twice.
document.querySelectorAll("form[data-busy-label]").forEach((form) => {
  const button = form.querySelector('button[type="submit"]');
  const status = form.querySelector("[data-busy-status]");
  const label = button.textContent;

  form.addEventListener("submit", () => {
    button.textContent = form.dataset.busyLabel;
    if (status) status.textContent = form.dataset.busyText || "";
    // Disable on the next tick so this submission still goes through, but a
    // second click can't send it twice.
    setTimeout(() => { button.disabled = true; }, 0);
  });

  // Returning with the Back button can restore the page from the cache: reset it.
  window.addEventListener("pageshow", () => {
    button.disabled = false;
    button.textContent = label;
    if (status) status.textContent = "";
  });
});

// Move focus to what just arrived (an answer, or new suggestions), or to the
// first field that needs fixing, so keyboard and screen-reader users land there.
const focusTarget = document.querySelector(".is-invalid") || document.querySelector("[data-focus-on-load]");
if (focusTarget) {
  focusTarget.focus();
}
