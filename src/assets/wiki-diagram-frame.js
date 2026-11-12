(() => {
  "use strict";

  const outerOrigin = new URL(window.location.href).origin;
  const flow = /^(?:flowchart|graph)\s+(?:TB|TD|BT|RL|LR)\b/i;
  const otherDiagram = /^(?:sequenceDiagram|stateDiagram(?:-v2)?|erDiagram|classDiagram)\b/;
  const forbidden = /%%\{|^\s*---\s*$|(?:^|;)\s*(?:click|style|classDef|linkStyle)\b|\b(?:url|href)\s*[:(]|@\{[^}]*\b(?:img|icon)\s*:/im;
  const mermaid = window.mermaid;
  mermaid.initialize({
    startOnLoad: false,
    securityLevel: "strict",
    suppressErrorRendering: true,
    maxTextSize: 6000,
    maxEdges: 100,
    htmlLabels: false,
    theme: "base",
    themeVariables: {
      fontFamily: "system-ui, sans-serif",
      fontSize: "15px",
      primaryColor: "#251e32",
      primaryTextColor: "#f1ebfa",
      primaryBorderColor: "#9a80ba",
      secondaryColor: "#252330",
      tertiaryColor: "#1c1824",
      lineColor: "#c3aadf",
      textColor: "#f1ebfa",
      edgeLabelBackground: "#18141f",
      clusterBkg: "#211b2c",
      clusterBorder: "#625275",
    },
    flowchart: { htmlLabels: false, useMaxWidth: false },
  });

  window.addEventListener("message", async event => {
    if (event.source !== window.parent || event.origin !== outerOrigin) return;
    const request = event.data;
    if (request?.kind !== "wiki-diagram-render" || !Number.isSafeInteger(request.id) ||
        typeof request.source !== "string") return;
    const { id, source } = request;
    const title = source.split("\n").find(line => line.trim() && !line.trimStart().startsWith("%%"))?.trim() || "";
    const host = document.createElement("div");
    try {
      if (source.length > 6000 || forbidden.test(source) || !(flow.test(title) || otherDiagram.test(title))) {
        throw new Error("Unsupported Mermaid source");
      }
      document.body.append(host);
      const { svg } = await mermaid.render("wiki-mermaid-" + id, source, host);
      window.parent.postMessage({ kind: "wiki-diagram-result", id, svg }, outerOrigin);
    } catch {
      window.parent.postMessage({ kind: "wiki-diagram-result", id }, outerOrigin);
    } finally {
      host.remove();
    }
  });
  window.parent.postMessage({ kind: "wiki-diagram-ready" }, outerOrigin);
})();
