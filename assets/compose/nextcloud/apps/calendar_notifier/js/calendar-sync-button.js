(function () {
  'use strict';

  const BTN_ID = 'nc-calendar-force-sync-btn';

  function getRequestToken() {
    if (window.OC && window.OC.requestToken) return window.OC.requestToken;
    const head = document.querySelector('head[data-requesttoken]');
    return head ? head.getAttribute('data-requesttoken') : '';
  }

  function createButton() {
    const wrap = document.createElement('div');
    wrap.id = BTN_ID + '-wrap';
    wrap.style.cssText = 'padding: 6px 12px; display: flex; align-items: center; gap: 8px;';

    const btn = document.createElement('button');
    btn.id = BTN_ID;
    btn.type = 'button';
    btn.textContent = '↻ Sync Google';
    btn.title = 'Force immediate bidirectional sync between Nextcloud and Google Calendar';
    btn.style.cssText = [
      'width: 100%',
      'padding: 7px 12px',
      'border-radius: 8px',
      'border: 1px solid var(--color-border-dark, rgba(128,128,128,0.35))',
      'background: var(--color-background-hover, rgba(128,128,128,0.08))',
      'color: var(--color-main-text, inherit)',
      'font-size: 13px',
      'font-weight: 600',
      'cursor: pointer',
      'transition: opacity 0.15s ease',
    ].join(';');

    btn.addEventListener('click', async () => {
      if (btn.disabled) return;
      btn.disabled = true;
      btn.style.opacity = '0.65';
      btn.textContent = '↻ Synchronisation…';
      try {
        const res = await fetch('/apps/calendar_notifier/sync', {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            'requesttoken': getRequestToken(),
            'Accept': 'application/json',
          },
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.ok) {
          const sec = typeof data.duration_s === 'number' ? ` (${data.duration_s}s)` : '';
          btn.textContent = `✓ Synchronisé${sec}`;
          setTimeout(() => window.location.reload(), 600);
        } else {
          btn.textContent = '✗ Échec sync';
          btn.title = data.error || data.output || `HTTP ${res.status}`;
          setTimeout(() => {
            btn.disabled = false;
            btn.style.opacity = '1';
            btn.textContent = '↻ Sync Google';
          }, 3000);
        }
      } catch (err) {
        btn.textContent = '✗ Erreur réseau';
        btn.title = String(err);
        setTimeout(() => {
          btn.disabled = false;
          btn.style.opacity = '1';
          btn.textContent = '↻ Sync Google';
        }, 3000);
      }
    });

    wrap.appendChild(btn);
    return wrap;
  }

  function inject() {
    if (document.getElementById(BTN_ID)) return true;
    const nav =
      document.querySelector('#app-navigation-vue .app-navigation__list') ||
      document.querySelector('.app-navigation__list') ||
      document.querySelector('#app-navigation-vue') ||
      document.querySelector('nav.app-navigation');
    if (!nav) return false;

    const settings =
      nav.querySelector('.app-navigation-settings') ||
      document.querySelector('#app-settings');
    const el = createButton();
    if (settings && settings.parentElement) {
      settings.parentElement.insertBefore(el, settings);
    } else {
      nav.appendChild(el);
    }
    return true;
  }

  function boot() {
    if (inject()) return;
    const obs = new MutationObserver(() => {
      if (inject()) obs.disconnect();
    });
    obs.observe(document.documentElement, { childList: true, subtree: true });
    setTimeout(() => obs.disconnect(), 15000);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
