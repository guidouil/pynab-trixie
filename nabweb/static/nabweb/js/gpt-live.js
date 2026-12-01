(() => {
  const session = document.getElementById('gpt-live-session');
  const label = document.getElementById('gpt-live-state');
  const error = document.getElementById('gpt-live-error');
  const start = document.getElementById('gpt-live-start');
  const stop = document.getElementById('gpt-live-stop');
  const notice = document.getElementById('gpt-live-request');
  const runningStates = new Set(['activating', 'active', 'deactivating']);
  let attempts = notice ? 4 : 0;

  async function refresh() {
    try {
      const response = await fetch(session.dataset.statusUrl, {cache: 'no-store'});
      if (!response.ok) return;
      const status = await response.json();
      if (label.textContent !== status.label) label.textContent = status.label;
      if (error.textContent !== status.error) error.textContent = status.error;
      error.hidden = !status.error;
      if (start) start.hidden = !status.can_start;
      if (stop) stop.hidden = !status.can_stop;

      if (attempts > 0) {
        attempts = status.state === notice.dataset.initialState ? attempts - 1 : 0;
      }
      if (notice && attempts === 0) notice.hidden = true;
      if (runningStates.has(status.state) || attempts > 0) {
        window.setTimeout(refresh, 1500);
      }
    } catch {
      // The manual refresh link remains available when the connection drops.
    }
  }

  if (attempts || runningStates.has(session.dataset.state)) {
    window.setTimeout(refresh, 1000);
  }
})();
