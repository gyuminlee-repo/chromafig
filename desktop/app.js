const POLL_MS = 300;

async function poll() {
  let status;
  try {
    status = await window.__TAURI__.core.invoke("startup_status");
  } catch (err) {
    show("chromafig could not start", String(err));
    return;
  }
  if (status.state === "failed") {
    show("chromafig could not start", status.message);
    return;
  }
  setTimeout(poll, POLL_MS);
}

function show(title, detail) {
  document.getElementById("title").textContent = title;
  const pre = document.getElementById("detail");
  pre.textContent = detail;
  pre.hidden = false;
}

poll();
