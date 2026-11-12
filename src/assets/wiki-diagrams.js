(() => {
  "use strict";

  const reader = ".wiki-reader-body, #preview-text, .detail-body";
  const frameUrl = new URL("wiki-diagram-frame.html", document.currentScript.src).href;
  const diagramBlocks = new WeakSet();
  const waiting = new Map();
  let frame;
  let ready;
  let nextId = 0;

  function loadFrame() {
    if (ready) return ready;
    ready = new Promise((resolve, reject) => {
      frame = document.createElement("iframe");
      frame.className = "wiki-diagram-staging";
      frame.title = "Wiki diagram renderer";
      frame.setAttribute("aria-hidden", "true");
      frame.setAttribute("sandbox", "allow-scripts");
      frame.tabIndex = -1;
      const timeout = setTimeout(() => reject(new Error("Diagram renderer unavailable")), 10000);
      function receive(event) {
        if (event.source !== frame.contentWindow || event.origin !== "null") return;
        if (event.data?.kind === "wiki-diagram-ready") {
          clearTimeout(timeout);
          resolve();
        } else if (event.data?.kind === "wiki-diagram-result") {
          waiting.get(event.data.id)?.(event.data.svg);
        }
      }
      window.addEventListener("message", receive);
      frame.src = frameUrl;
      document.body.append(frame);
    });
    return ready;
  }

  async function requestDiagram(source) {
    await loadFrame();
    const id = ++nextId;
    return new Promise((resolve, reject) => {
      const timeout = setTimeout(() => {
        waiting.delete(id);
        reject(new Error("Diagram rendering timed out"));
      }, 10000);
      waiting.set(id, svg => {
        clearTimeout(timeout);
        waiting.delete(id);
        if (typeof svg === "string" && svg.length < 1000000) resolve(svg);
        else reject(new Error("Diagram is invalid or too large"));
      });
      frame.contentWindow.postMessage({ kind: "wiki-diagram-render", id, source }, "*");
    });
  }

  function diagramButton(label, action, accessibleLabel) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "wiki-diagram-button";
    button.textContent = label;
    if (accessibleLabel) button.setAttribute("aria-label", accessibleLabel);
    button.addEventListener("click", action);
    return button;
  }

  function openFullSize(content) {
    const view = document.createElement("dialog");
    view.className = "wiki-diagram-dialog";
    view.setAttribute("aria-label", "Diagram viewer");
    const toolbar = document.createElement("div");
    toolbar.className = "wiki-diagram-toolbar";
    const scroll = document.createElement("div");
    scroll.className = "wiki-diagram-dialog-scroll";
    scroll.tabIndex = 0;
    scroll.setAttribute("aria-label", "Diagram viewport");
    const surface = document.createElement("div");
    surface.className = "wiki-diagram-surface";
    const bounds = document.createElement("div");
    bounds.className = "wiki-diagram-bounds";
    const copy = content.cloneNode(true);
    copy.classList.add("wiki-diagram-dialog-content");
    copy.removeAttribute("tabindex");
    bounds.append(copy);
    surface.append(bounds);
    scroll.append(surface);

    let factor = 1;
    let fitted = true;
    let dragging;
    const percent = document.createElement("output");
    percent.setAttribute("aria-live", "polite");
    function applyScale(fit, requested) {
      const width = copy.offsetWidth;
      const height = copy.offsetHeight;
      if (!width || !height) return;
      const viewport = scroll.getBoundingClientRect();
      const insets = getComputedStyle(surface);
      const availableWidth = scroll.clientWidth - parseFloat(insets.paddingLeft) - parseFloat(insets.paddingRight);
      const availableHeight = scroll.clientHeight - parseFloat(insets.paddingTop) - parseFloat(insets.paddingBottom);
      const previous = bounds.getBoundingClientRect();
      const centerX = viewport.left + scroll.clientWidth / 2;
      const centerY = viewport.top + scroll.clientHeight / 2;
      const x = previous.width ? (centerX - previous.left) / previous.width : .5;
      const y = previous.height ? (centerY - previous.top) / previous.height : .5;
      fitted = fit;
      const fittedScale = Math.min(1, Math.max(1, availableWidth - 1) / width, Math.max(1, availableHeight - 1) / height);
      factor = fit ? fittedScale : Math.max(Math.min(.25, fittedScale), Math.min(4, requested));
      bounds.style.width = `${width * factor}px`;
      bounds.style.height = `${height * factor}px`;
      copy.style.transform = `scale(${factor})`;
      const resized = bounds.getBoundingClientRect();
      scroll.scrollLeft += resized.left + resized.width * (fit ? .5 : x) - centerX;
      scroll.scrollTop += resized.top + resized.height * (fit ? .5 : y) - centerY;
      scroll.classList.toggle("wiki-diagram-can-pan", resized.width > availableWidth || resized.height > availableHeight);
      fitButton.setAttribute("aria-pressed", String(fit));
      zoomOut.disabled = factor <= Math.min(.25, fittedScale);
      zoomIn.disabled = factor >= 4;
      percent.value = `${Math.max(1, Math.floor(factor * 100))}%`;
    }

    const close = diagramButton("Close", () => view.close());
    close.classList.add("wiki-diagram-close");
    const fitButton = diagramButton("Fit", () => applyScale(true), "Fit diagram");
    const actual = diagramButton("100%", () => applyScale(false, 1), "Actual size");
    const zoomOut = diagramButton("−", () => applyScale(false, factor / 1.25), "Zoom out");
    const zoomIn = diagramButton("+", () => applyScale(false, factor * 1.25), "Zoom in");
    toolbar.append(close, fitButton, actual, zoomOut, zoomIn, percent);
    view.append(toolbar, scroll);

    scroll.addEventListener("pointerdown", event => {
      if (event.pointerType !== "mouse" || event.button !== 0 || !event.target.closest(".wiki-diagram-bounds")
          || !scroll.classList.contains("wiki-diagram-can-pan")) return;
      event.preventDefault();
      dragging = { id: event.pointerId, x: event.clientX, y: event.clientY,
        left: scroll.scrollLeft, top: scroll.scrollTop };
      scroll.setPointerCapture(event.pointerId);
      scroll.classList.add("wiki-diagram-is-panning");
    });
    scroll.addEventListener("pointermove", event => {
      if (dragging?.id !== event.pointerId) return;
      scroll.scrollLeft = dragging.left + dragging.x - event.clientX;
      scroll.scrollTop = dragging.top + dragging.y - event.clientY;
    });
    scroll.addEventListener("lostpointercapture", () => {
      dragging = null;
      scroll.classList.remove("wiki-diagram-is-panning");
    });

    const resize = new ResizeObserver(() => applyScale(fitted, factor));
    view.addEventListener("close", () => {
      resize.disconnect();
      view.remove();
    }, { once: true });
    document.body.append(view);
    view.showModal();
    applyScale(true);
    resize.observe(scroll);
    close.focus();
  }

  function fullSizeButton(content) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "View full size";
    button.className = "wiki-diagram-button";
    button.addEventListener("click", () => openFullSize(content));
    return button;
  }

  function renderedImage(svg) {
    const root = new DOMParser().parseFromString(svg, "image/svg+xml").documentElement;
    if (root.localName !== "svg") throw new Error("Invalid diagram output");
    const dimensions = (root.getAttribute("viewBox") || "").split(/\s+/).map(Number);
    const width = Math.ceil(dimensions[2]);
    const height = Math.ceil(dimensions[3]);
    if (!Number.isFinite(width) || !Number.isFinite(height) || width < 1 || height < 1) {
      throw new Error("Invalid diagram size");
    }
    root.setAttribute("width", width);
    root.setAttribute("height", height);
    root.style.removeProperty("max-width");
    const image = document.createElement("img");
    image.className = "wiki-diagram-image";
    image.alt = root.querySelector("title")?.textContent.trim() || "Mermaid diagram. Text is available under Diagram source.";
    image.width = width;
    image.height = height;
    image.src = "data:image/svg+xml;charset=UTF-8," + encodeURIComponent(new XMLSerializer().serializeToString(root));
    return image;
  }

  async function render(pre, source) {
    try {
      if (source.length > 6000) throw new Error("Diagram source is too large");
      const svg = await requestDiagram(source);
      const image = renderedImage(svg);
      if (!pre.isConnected) return;
      const figure = document.createElement("figure");
      figure.className = "wiki-diagram";
      const tools = document.createElement("div");
      tools.className = "wiki-diagram-controls";
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "Diagram source";
      const code = pre.cloneNode(true);
      code.tabIndex = 0;
      details.append(summary, code);
      tools.append(fullSizeButton(image));
      figure.append(image, tools, details);
      const original = pre.nextElementSibling;
      if (original?.matches("pre") && original.querySelector(":scope > code.language-diagram-source")) {
        const history = document.createElement("details");
        const label = document.createElement("summary");
        label.textContent = "Original text diagram";
        original.tabIndex = 0;
        history.append(label, original);
        figure.append(history);
      }
      pre.replaceWith(figure);
    } catch {
      if (!pre.isConnected) return;
      const status = document.createElement("p");
      status.className = "wiki-diagram-status";
      status.textContent = "This Mermaid diagram could not be displayed. Its source is shown below.";
      pre.before(status);
    }
  }

  function textDiagramImage(source) {
    const ns = "http://www.w3.org/2000/svg";
    const lines = source.trimEnd().split("\n");
    if (lines.length > 120 || source.length > 10000) return null;
    const rows = lines.map(line => {
      let expanded = "";
      for (const char of line) expanded += char === "\t" ? " ".repeat(4 - expanded.length % 4) : char;
      return expanded;
    });
    const width = 28 + Math.max(...rows.map(line => Array.from(line).length)) * 9;
    const height = 26 + rows.length * 21;
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    const title = document.createElementNS(ns, "title");
    title.textContent = "Original text diagram. The text can be opened below.";
    svg.append(title);
    for (const [index, line] of rows.entries()) {
      const row = document.createElementNS(ns, "text");
      row.setAttribute("x", "14");
      row.setAttribute("y", String(22 + index * 21));
      row.setAttribute("font-family", "monospace");
      row.setAttribute("font-size", "14");
      row.setAttribute("fill", "#e2e0ec");
      row.setAttributeNS("http://www.w3.org/XML/1998/namespace", "xml:space", "preserve");
      row.textContent = line;
      svg.append(row);
    }
    return renderedImage(new XMLSerializer().serializeToString(svg));
  }

  const overflowObserver = new ResizeObserver(entries => {
    for (const {target: pre} of entries) {
      if (!pre.isConnected) {
        overflowObserver.unobserve(pre);
        continue;
      }
      const wide = pre.scrollWidth > pre.clientWidth + 1;
      pre.classList.toggle("wiki-code-overflow", wide);
      if (wide) {
        pre.tabIndex = 0;
        pre.setAttribute("aria-label", "Code block, scroll horizontally for more");
      } else {
        pre.removeAttribute("tabindex");
        pre.removeAttribute("aria-label");
      }
      if (pre.matches(".wiki-legacy-diagram > pre")) {
        pre.parentElement.querySelector("button").hidden = !wide;
      }
    }
  });

  function prepare(pre) {
    if (diagramBlocks.has(pre) || !pre.closest(reader) || pre.closest(".wiki-diagram, .wiki-diagram-dialog")) return;
    diagramBlocks.add(pre);
    const code = pre.querySelector(":scope > code");
    if (!code) return;
    if (code.classList.contains("language-mermaid")) {
      void render(pre, code.textContent.trim());
    }
    const source = code.textContent;
    const boxes = /^[ \t]*[┌└┬├┤│┼╔╚╠╬](?:[─═━]{2,}|[ \t]+[└├┤│┼╠╬])/m.test(source);
    const visual = boxes || (source.match(/(?:--?>|[→⇒↳↓▼])/g) || []).length >= 2;
    const structure = !code.className && boxes;
    if (visual && (code.matches(".language-text, .language-ascii, .language-plaintext, .language-txt") || structure)) {
      const image = textDiagramImage(source);
      if (image) {
        const figure = document.createElement("figure");
        figure.className = "wiki-diagram wiki-text-diagram";
        const tools = document.createElement("div");
        tools.className = "wiki-diagram-controls";
        const details = document.createElement("details");
        const summary = document.createElement("summary");
        summary.textContent = "Diagram text";
        tools.append(fullSizeButton(image));
        pre.tabIndex = 0;
        pre.before(figure);
        details.append(summary, pre);
        figure.append(image, tools, details);
        return;
      }
      const group = document.createElement("div");
      group.className = "wiki-legacy-diagram";
      const button = fullSizeButton(pre);
      button.hidden = true;
      pre.before(group);
      group.append(pre, button);
    }
    overflowObserver.observe(pre);
  }

  function scan(node) {
    if (node.nodeType !== Node.ELEMENT_NODE && node !== document) return;
    if (node.matches?.("pre")) prepare(node);
    node.querySelectorAll("pre").forEach(prepare);
  }

  new MutationObserver(records => {
    for (const record of records) {
      record.addedNodes.forEach(scan);
      for (const removed of record.removedNodes) {
        if (removed.isConnected || removed.nodeType !== Node.ELEMENT_NODE) continue;
        if (removed.matches("pre")) overflowObserver.unobserve(removed);
        removed.querySelectorAll("pre").forEach(pre => overflowObserver.unobserve(pre));
      }
    }
  }).observe(document.body, { childList: true, subtree: true });
  scan(document);
})();
