(function () {
  'use strict';

  const match = location.pathname.match(/^\/launch\/([a-zA-Z0-9_-]+)/);
  if (!match) return;

  const launchId = match[1];
  let attempts = 0;

  async function tick() {
    attempts += 1;
    try {
      const resp = await fetch(`/api/launch_intent?launch_id=${encodeURIComponent(launchId)}&reader=launch_bridge`, {
        cache: 'no-store',
      });
      const json = await resp.json();
      if (json && json.status === 'success' && json.data && json.data.url) {
        location.replace(json.data.url);
        return;
      }
    } catch (e) {}
    if (attempts < 120) {
      setTimeout(tick, Math.min(400 + attempts * 80, 2000));
    }
  }

  tick();
})();
