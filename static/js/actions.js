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
 *
 * Вызываются только функции из реестра ACTIONS: разметка, вставленная из данных,
 * не может вызвать произвольную глобальную функцию. Новую функцию страницы
 * добавьте в реестр (тест apps/core/tests/test_cov_csp.py сверяет его с шаблонами).
 */
(function () {
  "use strict";

  const ACTIONS = new Set([
    "captureDepth", "capturePointCloudRaw", "capturePointMap", "captureRgb", "checkHealth",
    "createCounting", "discoverDevices", "finishSession", "openPreview", "overrideAssessment",
    "reconstruct", "reload", "runPipeline", "runScore", "startMulti", "startRecording",
    "startSession", "stopMulti", "stopRec", "stopRecording", "submitAddCamera",
    "submitReviewDecision", "togglePreview", "toggleSidebar",
  ]);

  function call(el, attr) {
    const name = el.getAttribute(attr);
    const fn = ACTIONS.has(name) ? window[name] : undefined;
    if (typeof fn !== "function") {
      console.error("actions.js: функция вне реестра или не найдена: " + name);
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

  // Прокручиваемая область без ссылок и полей (широкая таблица на узком экране)
  // получает tabindex="0": её можно прокрутить с клавиатуры (WCAG 2.1.1).
  const FOCUSABLE = "a[href], button, input, select, textarea, [tabindex]:not([data-scroll-focus])";

  function scrollRegionsFocusable() {
    const main = document.querySelector("main") || document.body;
    main.querySelectorAll("div, pre, section, ul, ol").forEach(function (el) {
      const style = getComputedStyle(el);
      const overflow = style.overflowX + " " + style.overflowY;
      const scrollable = /auto|scroll/.test(overflow) &&
        (el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1);
      if (scrollable && !el.querySelector(FOCUSABLE)) {
        if (!el.hasAttribute("tabindex")) {
          el.setAttribute("tabindex", "0");
          el.setAttribute("data-scroll-focus", "");
        }
      } else if (el.hasAttribute("data-scroll-focus")) {
        el.removeAttribute("tabindex");
        el.removeAttribute("data-scroll-focus");
      }
    });
  }

  let resizeTimer = null;
  window.addEventListener("resize", function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(scrollRegionsFocusable, 200);
  });
  window.addEventListener("load", scrollRegionsFocusable);
  if (document.readyState !== "loading") scrollRegionsFocusable();
  else document.addEventListener("DOMContentLoaded", scrollRegionsFocusable);
})();
