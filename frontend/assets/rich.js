import { button, copy, download, node, report, safeURL } from "./ui.js";

let renderer;
let diagramSequence = 0;
let diagrams;

function diagramLibrary() {
  if (!diagrams) {
    diagrams = new Promise((resolve, reject) => {
      const script = node("script");
      script.src = "/assets/vendor/mermaid.js";
      script.onload = () => {
        window.mermaid.initialize({ startOnLoad: false, securityLevel: "strict", maxTextSize: 30_000, maxEdges: 150 });
        resolve(window.mermaid);
      };
      script.onerror = reject;
      document.head.append(script);
    });
  }
  return diagrams;
}

function codeBlock(pre, actions) {
  const code = pre.querySelector("code");
  if (!code) return;
  const language = [...code.classList].find(item => item.startsWith("language-"))?.slice(9) || "text";
  const text = code.textContent.trimEnd();
  if (language === "nexa-chart") {
    const chart = interactiveChart(text);
    if (chart) {
      pre.replaceWith(chart);
      return;
    }
  }
  const shell = node("div", null, "code-block");
  const tools = node("div", null, "code-tools");
  tools.append(node("span", language));
  tools.append(button("Copy", () => copy(text).then(() => report("Code copied.")).catch(error => report(error.message, true))));
  tools.append(button("Download", () => download("nexa-code." + extension(language), text)));
  tools.append(button("Expand", () => actions.openArtifact({ name: "Code snippet", language, content: text })));
  if (language === "mermaid" && text.length <= 30_000) {
    const preview = node("div", null, "diagram");
    diagramLibrary().then(async mermaid => {
      if (!preview.isConnected) return;
      const drawing = await mermaid.render("nexa-diagram-" + ++diagramSequence, text);
      const svg = window.DOMPurify.sanitize(drawing.svg, {
        USE_PROFILES: { svg: true, svgFilters: true },
        FORBID_TAGS: ["a", "foreignObject", "script"],
      });
      preview.innerHTML = svg;
    }).catch(() => {
      preview.textContent = "The diagram could not be rendered.";
    });
    shell.append(tools, preview);
  }
  pre.replaceWith(shell);
  if (!tools.isConnected) shell.append(tools);
  shell.append(pre);
  if (window.hljs?.getLanguage(language)) window.hljs.highlightElement(code);
}

function interactiveChart(text) {
  let data;
  try { data = JSON.parse(text); } catch { return null; }
  if (!Array.isArray(data?.labels) || !Array.isArray(data.values)
    || data.labels.length !== data.values.length || !data.labels.length || data.labels.length > 20
    || !data.labels.every(value => typeof value === "string")
    || !data.values.every(value => typeof value === "number" && Number.isFinite(value))) return null;
  const chart = node("figure", null, "interactive-chart");
  chart.append(node("figcaption", typeof data.title === "string" ? data.title.slice(0, 100) : "Data chart"));
  const largest = Math.max(...data.values.map(Math.abs)) || 1;
  const selected = node("p", "Select a row for the exact value.");
  selected.setAttribute("role", "status");
  for (const [index, label] of data.labels.entries()) {
    const value = data.values[index];
    const labelText = label.slice(0, 60);
    const bar = button("", () => { selected.textContent = labelText + " · " + value.toLocaleString(); }, "chart-row");
    const meter = node("meter");
    meter.min = 0;
    meter.max = largest;
    meter.value = Math.abs(value);
    meter.setAttribute("aria-hidden", "true");
    bar.setAttribute("aria-label", labelText + " " + value);
    bar.append(node("span", labelText), meter, node("strong", value.toLocaleString()));
    chart.append(bar);
  }
  chart.append(selected, button("Download data", () => download("nexa-chart.json", text)));
  return chart;
}

export function extension(language) {
  return ({ javascript: "js", typescript: "ts", python: "py", markdown: "md", text: "txt" })[language] || language;
}

export function rich(target, text, actions, { streaming = false } = {}) {
  if (!window.marked || !window.DOMPurify) {
    target.replaceChildren(node("div", text, "plain-reply"));
    return;
  }
  renderer ||= new window.marked.Marked({ gfm: true, breaks: false });
  const parsed = renderer.parse(text.slice(0, 160_000));
  const fragment = window.DOMPurify.sanitize(parsed, {
    RETURN_DOM_FRAGMENT: true,
    ALLOWED_TAGS: ["p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "em", "del",
      "a", "blockquote", "ul", "ol", "li", "pre", "code", "table", "thead", "tbody", "tr", "th", "td", "img"],
    ALLOWED_ATTR: ["href", "title", "class", "alt", "src"],
  });
  for (const anchor of fragment.querySelectorAll("a")) {
    const href = safeURL(anchor.getAttribute("href"));
    if (!href) {
      anchor.replaceWith(anchor.textContent);
    } else {
      anchor.href = href;
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";
    }
  }
  for (const image of fragment.querySelectorAll("img")) {
    const source = image.getAttribute("src") || "";
    if (!/^\/api\/files\/[0-9a-f-]+\/content$/i.test(source)) {
      image.replaceWith(image.alt || "");
    } else {
      image.loading = "lazy";
    }
  }
  target.replaceChildren(fragment);
  if (streaming) return;
  window.renderMathInElement?.(target, {
    delimiters: [{ left: "$$", right: "$$", display: true }, { left: "$", right: "$", display: false },
      { left: "\\(", right: "\\)", display: false }, { left: "\\[", right: "\\]", display: true }],
    trust: false, throwOnError: false, maxExpand: 100,
  });
  for (const pre of target.querySelectorAll("pre")) codeBlock(pre, actions);
}

export function sourcesList(items) {
  const list = node("div", null, "source-list");
  for (const item of items) {
    const url = safeURL(item.url);
    if (!url) continue;
    const anchor = node("a", item.title);
    anchor.href = url;
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    if (item.date) anchor.title = item.date;
    list.append(anchor);
  }
  return list;
}
