/*
 * Konva-аннотатор bbox для apps.cv_lab.
 *
 * Поддерживает:
 *  - рисование bbox мышью (mousedown → mousemove → mouseup),
 *  - выделение существующего bbox по клику,
 *  - удаление выделенного по Delete / Backspace,
 *  - выбор класса (1–9 на клавиатуре или клик в боковой панели),
 *  - zoom (wheel) и pan (пробел + drag),
 *  - стрелки ←/→ — навигация по кадрам.
 *
 * Все операции синхронизируются с сервером через REST (/api/v1/cv/lab/annotations/).
 */
(function () {
  "use strict";
  // Каталог переводов подключается через /jsi18n/; без него — исходные строки.
  const gettext = window.gettext || ((s) => s);

  const dataEl = document.getElementById("annotatorData");
  if (!dataEl) return;
  const data = JSON.parse(dataEl.textContent);
  const container = document.getElementById("konvaContainer");
  if (!container || !data.image_url) return;

  // ------------------------------------------------------------------
  // CSRF + REST helpers
  // ------------------------------------------------------------------
  function csrf() {
    // cookie csrftoken — HttpOnly; токен отдаёт <meta name="csrf-token"> в base.html
    return document.querySelector('meta[name="csrf-token"]')?.content || '';
  }

  async function api(method, url, body) {
    const opts = {
      method,
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrf() },
    };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const r = await fetch(url, opts);
    if (!r.ok) {
      throw new Error(`${method} ${url} → ${r.status}: ${await r.text()}`);
    }
    if (r.status === 204) return null;
    return r.json();
  }

  // ------------------------------------------------------------------
  // Состояние
  // ------------------------------------------------------------------
  const state = {
    classes: data.classes && data.classes.length ? data.classes : [{ id: 0, name: "sheep" }],
    activeClass: null,
    annotations: data.annotations || [], // {id, class_id, class_name, bbox_json, _shape}
    drawing: null, // {start: {x, y}, rect: Konva.Rect}
    selected: null, // shape
    isSpaceDown: false,
    imageWidth: data.width || 0,
    imageHeight: data.height || 0,
  };
  state.activeClass = state.classes[0];

  // ------------------------------------------------------------------
  // Загрузка изображения и установка размеров stage
  // ------------------------------------------------------------------
  const img = new Image();
  img.crossOrigin = "anonymous";
  img.src = data.image_url;
  img.onload = function () {
    if (!state.imageWidth) state.imageWidth = img.naturalWidth;
    if (!state.imageHeight) state.imageHeight = img.naturalHeight;
    initKonva();
  };
  img.onerror = function () {
    container.innerHTML = '<div class="alert alert-danger m-3">' + gettext("Не удалось загрузить кадр.") + '</div>';
  };

  let stage, imageLayer, bboxLayer, drawLayer, konvaImage;

  function initKonva() {
    const containerWidth = container.clientWidth || 800;
    const aspect = state.imageHeight / state.imageWidth;
    const stageHeight = Math.round(containerWidth * aspect);
    container.style.height = stageHeight + "px";

    stage = new Konva.Stage({
      container: "konvaContainer",
      width: containerWidth,
      height: stageHeight,
      draggable: false,
    });
    imageLayer = new Konva.Layer();
    bboxLayer = new Konva.Layer();
    drawLayer = new Konva.Layer();

    // Масштаб stage относительно оригинального изображения.
    const scale = containerWidth / state.imageWidth;
    konvaImage = new Konva.Image({
      image: img,
      x: 0,
      y: 0,
      width: state.imageWidth,
      height: state.imageHeight,
    });
    imageLayer.add(konvaImage);
    imageLayer.scale({ x: scale, y: scale });
    bboxLayer.scale({ x: scale, y: scale });
    drawLayer.scale({ x: scale, y: scale });

    stage.add(imageLayer);
    stage.add(bboxLayer);
    stage.add(drawLayer);

    // Существующие bbox
    for (const ann of state.annotations) {
      addBboxShape(ann);
    }

    bindEvents();
    bindClassPanel();
    bindBboxPanelDeletes();
    setActiveClass(state.activeClass);
  }

  // ------------------------------------------------------------------
  // Рисование bbox
  // ------------------------------------------------------------------
  function bindEvents() {
    stage.on("mousedown touchstart", function (ev) {
      if (state.isSpaceDown) return; // pan mode
      if (ev.target !== konvaImage) return; // клик по существующему shape → select
      const pos = imageLayer.getRelativePointerPosition();
      state.drawing = {
        start: pos,
        rect: new Konva.Rect({
          x: pos.x,
          y: pos.y,
          width: 0,
          height: 0,
          stroke: "#ff5722",
          strokeWidth: 2,
          dash: [4, 4],
        }),
      };
      drawLayer.add(state.drawing.rect);
    });

    stage.on("mousemove touchmove", function () {
      if (!state.drawing) return;
      const pos = imageLayer.getRelativePointerPosition();
      const r = state.drawing.rect;
      r.width(pos.x - state.drawing.start.x);
      r.height(pos.y - state.drawing.start.y);
      drawLayer.batchDraw();
    });

    stage.on("mouseup touchend", async function () {
      if (!state.drawing) return;
      const r = state.drawing.rect;
      const x1 = Math.min(r.x(), r.x() + r.width());
      const y1 = Math.min(r.y(), r.y() + r.height());
      const x2 = Math.max(r.x(), r.x() + r.width());
      const y2 = Math.max(r.y(), r.y() + r.height());
      r.destroy();
      drawLayer.draw();
      state.drawing = null;

      if (Math.abs(x2 - x1) < 5 || Math.abs(y2 - y1) < 5) return; // случайный клик

      try {
        const created = await api("POST", "/api/v1/cv/lab/annotations/", {
          item: data.item_id,
          class_id: state.activeClass.id,
          class_name: state.activeClass.name,
          bbox_json: makeBboxJson(x1, y1, x2, y2),
        });
        state.annotations.push(created);
        addBboxShape(created);
        updateBboxCount();
      } catch (e) {
        alert(gettext("Ошибка создания рамки:") + " " + e.message);
      }
    });

    // Wheel zoom
    stage.on("wheel", function (ev) {
      ev.evt.preventDefault();
      const scaleBy = 1.05;
      const oldScale = imageLayer.scaleX();
      const pointer = stage.getPointerPosition();
      const mouseLocal = {
        x: (pointer.x - imageLayer.x()) / oldScale,
        y: (pointer.y - imageLayer.y()) / oldScale,
      };
      const newScale = ev.evt.deltaY > 0 ? oldScale / scaleBy : oldScale * scaleBy;
      const clamped = Math.max(0.2, Math.min(5, newScale));
      imageLayer.scale({ x: clamped, y: clamped });
      bboxLayer.scale({ x: clamped, y: clamped });
      drawLayer.scale({ x: clamped, y: clamped });
      const newPos = {
        x: pointer.x - mouseLocal.x * clamped,
        y: pointer.y - mouseLocal.y * clamped,
      };
      imageLayer.position(newPos);
      bboxLayer.position(newPos);
      drawLayer.position(newPos);
      stage.batchDraw();
    });

    // Keyboard
    document.addEventListener("keydown", function (ev) {
      if (ev.key === " " && !ev.repeat) {
        state.isSpaceDown = true;
        container.classList.add("panning");
        stage.draggable(true);
      }
      if (ev.key === "Delete" || ev.key === "Backspace") {
        if (state.selected && document.activeElement.tagName !== "INPUT" && document.activeElement.tagName !== "TEXTAREA") {
          ev.preventDefault();
          deleteAnnotation(state.selected._annId);
        }
      }
      if (ev.key === "ArrowLeft" && ev.altKey === false && document.activeElement.tagName === "BODY") {
        const link = document.querySelector('a[href*="annotator"][href*="' + (window.__prevId || "") + '"]');
        if (link) link.click();
      }
      // Class picker by number keys
      if (/^[1-9]$/.test(ev.key)) {
        const idx = parseInt(ev.key, 10) - 1;
        if (state.classes[idx]) setActiveClass(state.classes[idx]);
      }
    });
    document.addEventListener("keyup", function (ev) {
      if (ev.key === " ") {
        state.isSpaceDown = false;
        container.classList.remove("panning");
        stage.draggable(false);
      }
    });
  }

  function makeBboxJson(x1, y1, x2, y2) {
    const w = state.imageWidth || 1;
    const h = state.imageHeight || 1;
    return {
      abs: [x1, y1, x2, y2],
      norm: [x1 / w, y1 / h, x2 / w, y2 / h],
    };
  }

  function addBboxShape(ann) {
    const box = (ann.bbox_json && ann.bbox_json.abs) || [0, 0, 0, 0];
    const [x1, y1, x2, y2] = box;
    const rect = new Konva.Rect({
      x: x1,
      y: y1,
      width: x2 - x1,
      height: y2 - y1,
      stroke: "#43a047",
      strokeWidth: 2,
      name: "bbox",
    });
    rect._annId = ann.id;
    rect.on("click tap", function (ev) {
      ev.cancelBubble = true;
      selectShape(rect);
    });
    bboxLayer.add(rect);

    const label = new Konva.Label({ x: x1, y: y1 - 18 });
    label.add(new Konva.Tag({ fill: "rgba(67,160,71,0.85)" }));
    label.add(
      new Konva.Text({
        text: ann.class_name || "obj",
        fontSize: 12,
        fontFamily: "system-ui, sans-serif",
        padding: 2,
        fill: "white",
      })
    );
    label._annId = ann.id;
    bboxLayer.add(label);
    bboxLayer.draw();

    ann._shape = rect;
    ann._label = label;
  }

  function selectShape(rect) {
    if (state.selected) {
      state.selected.stroke("#43a047");
      state.selected.strokeWidth(2);
    }
    state.selected = rect;
    rect.stroke("#ff5722");
    rect.strokeWidth(3);
    bboxLayer.draw();
  }

  async function deleteAnnotation(annId) {
    try {
      await api("DELETE", "/api/v1/cv/lab/annotations/" + annId + "/");
      // remove shape + label
      state.annotations = state.annotations.filter((a) => {
        if (a.id === annId) {
          if (a._shape) a._shape.destroy();
          if (a._label) a._label.destroy();
          return false;
        }
        return true;
      });
      // remove from panel
      const li = document.querySelector('#bboxList li[data-ann-id="' + annId + '"]');
      if (li) li.remove();
      bboxLayer.draw();
      state.selected = null;
      updateBboxCount();
    } catch (e) {
      alert(gettext("Ошибка удаления:") + " " + e.message);
    }
  }

  function updateBboxCount() {
    const el = document.getElementById("bboxCount");
    if (el) el.textContent = state.annotations.length;
  }

  // ------------------------------------------------------------------
  // Боковая панель: классы и список bbox
  // ------------------------------------------------------------------
  function bindClassPanel() {
    document.querySelectorAll("#classList .class-row").forEach(function (row) {
      row.addEventListener("click", function () {
        const cid = parseInt(row.dataset.classId, 10);
        const cname = row.dataset.className;
        setActiveClass({ id: cid, name: cname });
      });
    });
  }

  function setActiveClass(cls) {
    state.activeClass = cls;
    document.querySelectorAll("#classList .class-row").forEach(function (row) {
      const cid = parseInt(row.dataset.classId, 10);
      row.classList.toggle("active", cid === cls.id);
    });
  }

  function bindBboxPanelDeletes() {
    document.querySelectorAll("#bboxList .delete-ann").forEach(function (btn) {
      btn.addEventListener("click", function (ev) {
        ev.preventDefault();
        const li = btn.closest("li[data-ann-id]");
        if (!li) return;
        deleteAnnotation(li.dataset.annId);
      });
    });
  }
})();
