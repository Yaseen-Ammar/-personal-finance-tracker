// Assistant page. The form works without JavaScript; this only adds feedback.
const assistantForm = document.getElementById("assistant-form");
if (assistantForm) {
  const button = document.getElementById("assistant-submit");
  const status = document.getElementById("assistant-status");
  const label = button.textContent;

  assistantForm.addEventListener("submit", () => {
    button.textContent = "Thinking…";
    status.textContent = "Working on your answer. This can take a few seconds.";
    // Disable on the next tick so this submission still goes through, but a
    // second click can't send the question twice.
    setTimeout(() => { button.disabled = true; }, 0);
  });

  // Returning with the Back button can restore this page from the cache: reset it.
  window.addEventListener("pageshow", () => {
    button.disabled = false;
    button.textContent = label;
    status.textContent = "";
  });
}

// After an answer, move focus to it so keyboard and screen-reader users land there.
const answerTitle = document.getElementById("answer-title");
if (answerTitle) {
  answerTitle.focus();
}
