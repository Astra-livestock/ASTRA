/*
 * Обработчики событий без встроенного JavaScript (CSP без 'unsafe-inline').
 *
 * Вместо onclick="fn('a', 1)" в разметке:
 *   data-action="fn" data-args='["a", 1]'   — клик вызывает глобальную функцию fn("a", 1);
 *   data-change-action="fn"                  — то же при изменении поля (change);
 *   data-autosubmit                          — изменение поля отправляет его форму;
 *   data-confirm="Текст"                     — форма отправляется только после подтверждения;
 *   data-back                                — ссылка «Назад» по истории браузера.
 *
 * Делегирование на document: работает и для разметки, вставленной скриптом позже.
 */
(function () {
  "use strict";

  function call(el, attr) {
    const name = el.getAttribute(attr);
    const fn = window[name];
    if (typeof fn !== "function") {
      console.error("actions.js: нет функции " + name);
      return;
    }
    let args = [];
    if (el.dataset.args) {
      args = JSON.parse(el.dataset.args);
    }
    fn.apply(el, args);
  }

  document.addEventListener("click", function (event) {
    const back = event.target.closest("[data-back]");
    if (back) {
      event.preventDefault();
      history.back();
      return;
    }
    const el = event.target.closest("[data-action]");
    if (el && !el.disabled) {
      if (el.tagName === "A") event.preventDefault();
      call(el, "data-action");
    }
  });

  document.addEventListener("change", function (event) {
    const el = event.target;
    if (el.hasAttribute("data-autosubmit") && el.form) {
      el.form.requestSubmit ? el.form.requestSubmit() : el.form.submit();
    } else if (el.hasAttribute("data-change-action")) {
      call(el, "data-change-action");
    }
  });

  document.addEventListener("submit", function (event) {
    const form = event.target;
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
      event.preventDefault();
    }
  });
})();
