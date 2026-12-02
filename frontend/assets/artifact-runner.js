/* Loaded by the isolated JavaScript preview document. */
(() => {
  const output = document.getElementById("console");
  const code = document.getElementById("program").value;
  const prefix = `
    const stringify = value => {
      try { return typeof value === "string" ? value : JSON.stringify(value) ?? String(value); }
      catch { return "[Unserializable value]"; }
    };
    for (const method of ["log", "info", "warn", "error"]) {
      console[method] = (...values) => postMessage(values.map(stringify).join(" ").slice(0, 1000));
    }
  `;
  const source = URL.createObjectURL(new Blob([prefix, "\n", code], { type: "application/javascript" }));
  let worker;
  try {
    worker = new Worker(source);
  } catch {
    output.textContent = "JavaScript preview is unavailable in this browser.";
    URL.revokeObjectURL(source);
    return;
  }
  let rows = 0;
  const stop = setTimeout(() => {
    worker.terminate();
    URL.revokeObjectURL(source);
    if (!rows) output.textContent = "No console output before the preview stopped.";
  }, 2000);
  worker.onmessage = event => {
    if (typeof event.data === "string" && rows++ < 24) output.append(document.createTextNode(event.data.slice(0, 1000) + "\n"));
    if (rows >= 24) worker.terminate();
  };
  worker.onerror = () => {
    output.append(document.createTextNode("The program reported an error.\n"));
    clearTimeout(stop);
    worker.terminate();
    URL.revokeObjectURL(source);
  };
})();
