// The yearly report's waiting page: ask the server for the job's status every
// few seconds and reload the page once the report is finished (or has failed).
// Without JavaScript the page reloads itself instead (a <noscript> refresh).
(() => {
  const status = document.querySelector("[data-report-status]");
  if (!status) return;

  const url = status.dataset.statusUrl;
  const FIRST_DELAY_MS = 3000;
  const MAX_DELAY_MS = 15000;
  const GIVE_UP_AFTER_MS = 10 * 60 * 1000; // a report is stopped long before this
  const MAX_FAILURES = 5;
  const started = Date.now();
  let delay = FIRST_DELAY_MS;
  let failures = 0;

  const stop = (text) => {
    status.textContent = text;
  };

  const check = async () => {
    try {
      const response = await fetch(url, { headers: { Accept: "application/json" }, cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const job = await response.json();
      failures = 0;
      if (job.status === "done" || job.status === "failed") {
        stop("Your report is ready. Loading it now.");
        window.location.reload();
        return;
      }
      if (job.status === "running") {
        status.textContent = "The AI is working on your report. This usually takes a minute or two.";
      }
    } catch (error) {
      failures += 1;
      if (failures >= MAX_FAILURES) {
        stop("Couldn't check on your report. Use “Check again” to see if it's ready.");
        return;
      }
    }
    if (Date.now() - started > GIVE_UP_AFTER_MS) {
      stop("This is taking longer than expected. Use “Check again” to see if it's ready.");
      return;
    }
    delay = Math.min(delay * 1.5, MAX_DELAY_MS);
    window.setTimeout(check, delay);
  };

  window.setTimeout(check, delay);
})();
