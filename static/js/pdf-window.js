'use strict';

// Opens same-origin PDF links marked with data-pdf-window in a named,
// resizable side-by-side browser window so annotators and reviewers can read
// the article alongside the interstitial sentences screen without hiding the
// main tab (which would also pause the active-time session timer).
(function () {
  function openPdfWindow(link) {
    const screenWidth = window.screen?.availWidth || window.innerWidth || 1280;
    const screenHeight = window.screen?.availHeight || window.innerHeight || 800;
    const width = Math.min(920, Math.max(640, Math.round(screenWidth * 0.48)));
    const height = Math.max(600, screenHeight - 80);
    const left = Math.max(0, screenWidth - width);
    const name = link.dataset.pdfWindow || 'loom-pdf-window';
    const features =
      `popup=yes,width=${width},height=${height},left=${left},top=40,` +
      'resizable=yes,scrollbars=yes';
    // Omit "noopener" in window.open features for this same-origin PDF view so
    // the browser returns the window handle: we can focus an already-open PDF
    // window instead of spawning duplicates, and detect popup blockers cleanly.
    const popup = window.open(link.href, name, features);
    if (popup) {
      popup.focus();
      return true;
    }
    return false;
  }

  document.addEventListener('click', (event) => {
    const link = event.target.closest('a[data-pdf-window]');
    if (!link) return;
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    ) {
      return;
    }
    event.preventDefault();
    if (!openPdfWindow(link)) {
      window.open(link.href, '_blank', 'noopener');
      const notice = document.getElementById('status-notice');
      if (notice) {
        notice.textContent =
          'Your browser blocked the separate PDF window, so the PDF was opened in a new tab instead. Allow popups for this site to open it side by side.';
        notice.hidden = false;
      }
    }
  });
})();
