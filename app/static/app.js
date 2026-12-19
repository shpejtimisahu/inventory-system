// Small page helpers. They live in this file, not in HTML attributes, because the
// Content Security Policy blocks inline JavaScript.
document.addEventListener("DOMContentLoaded", function () {
  // Click a field to select all of it (new API token).
  document.querySelectorAll("[data-select-on-click]").forEach(function (el) {
    el.addEventListener("click", function () { el.select(); });
  });
  // Submit the form as soon as the value changes (role picker on the Users page).
  document.querySelectorAll("[data-autosubmit]").forEach(function (el) {
    el.addEventListener("change", function () { el.form.submit(); });
  });
  // "Go back" on error pages: use the browser history when there is one.
  document.querySelectorAll("[data-back]").forEach(function (el) {
    el.addEventListener("click", function (e) {
      if (window.history.length > 1) { e.preventDefault(); window.history.back(); }
    });
  });
  // Bar widths on the Reports page (inline style attributes are blocked by the CSP).
  document.querySelectorAll("[data-width]").forEach(function (el) {
    el.style.width = Math.max(0, Math.min(100, parseFloat(el.dataset.width) || 0)) + "%";
  });
});
