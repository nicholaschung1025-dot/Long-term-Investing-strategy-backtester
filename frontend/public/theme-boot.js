// Synchronously apply the persisted theme before first paint.
// External classic script (CSP script-src 'self' compliant): no inline code in index.html.
// Key/values match src/App.tsx: localStorage["folio-theme"] = "light" | "dark".
(function () {
  var stored;
  try {
    stored = localStorage.getItem("folio-theme");
  } catch (e) {
    stored = null;
  }
  if (stored === "light" || stored === "dark") {
    document.documentElement.dataset.theme = stored;
  }
})();
