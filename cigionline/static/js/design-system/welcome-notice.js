export default function initWelcomeNotice() {
  const notice = document.querySelector('[data-ds-welcome-notice]');
  if (!notice) return;

  const seenKey = 'cigionline.redesign-welcome-seen';
  try {
    if (window.localStorage.getItem(seenKey)) return;
    window.localStorage.setItem(seenKey, '1');
  } catch {
    // Leave the notice hidden if the browser cannot remember showing it.
    return;
  }

  const dismiss = notice.querySelector('button');
  dismiss.addEventListener('click', () => {
    notice.hidden = true;
    document.getElementById('main-content').focus({ preventScroll: true });
  });

  // Hide the notice in any snapshot restored by the browser's back button.
  window.addEventListener(
    'pagehide',
    () => {
      notice.hidden = true;
    },
    { once: true },
  );

  notice.hidden = false;
}
