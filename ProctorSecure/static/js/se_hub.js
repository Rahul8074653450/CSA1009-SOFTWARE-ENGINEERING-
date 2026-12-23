/* =====================================================
   PROCTORSECURE — SOFTWARE ENGINEERING INTEGRATION HUB
   Client-side interactions, CSRF fetch & Draw.io bridge
   ===================================================== */

(function () {
    "use strict";

    function getCsrfToken() {
        const meta = document.querySelector('meta[name="se-csrf-token"]');
        return meta ? meta.getAttribute("content") : "";
    }

    // Copy command buttons
    document.addEventListener("click", function (event) {
        const btn = event.target.closest("[data-copy-text]");
        if (!btn) return;

        const text = btn.getAttribute("data-copy-text") || "";
        const original = btn.textContent;

        function markCopied() {
            btn.textContent = "Copied!";
            setTimeout(function () {
                btn.textContent = original;
            }, 1600);
        }

        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(text).then(markCopied).catch(function () {
                fallbackCopy(text, markCopied);
            });
        } else {
            fallbackCopy(text, markCopied);
        }
    });

    function fallbackCopy(text, onSuccess) {
        const temp = document.createElement("textarea");
        temp.value = text;
        temp.style.position = "fixed";
        temp.style.opacity = "0";
        document.body.appendChild(temp);
        temp.select();
        try {
            if (document.execCommand("copy")) {
                onSuccess();
            }
        } finally {
            document.body.removeChild(temp);
        }
    }

    // Loading state for forms with data-loading-text
    document.addEventListener("submit", function (event) {
        const form = event.target;
        const submitBtn = form.querySelector("[data-loading-text]");
        if (!submitBtn) return;

        const loadingText = submitBtn.getAttribute("data-loading-text") || "Working...";
        submitBtn.disabled = true;
        submitBtn.innerHTML = '<span class="se-spinner"></span> ' + loadingText;
    });

    // Jira select all / clear checkboxes
    document.addEventListener("click", function (event) {
        const toggleBtn = event.target.closest("[data-toggle-tasks]");
        if (!toggleBtn) return;
        const mode = toggleBtn.getAttribute("data-toggle-tasks");
        document.querySelectorAll('input[name="task_titles"]').forEach(function (box) {
            box.checked = mode === "all";
        });
    });

    // Draw.io Embed Editor Bridge
    const modal = document.getElementById("drawioEditorModal");
    const iframe = document.getElementById("drawioEmbedFrame");
    const statusLabel = document.getElementById("drawioEditorStatus");
    const titleLabel = document.getElementById("drawioEditorTitle");
    const closeBtn = document.getElementById("closeDrawioModal");

    let activeDiagramKey = null;
    let activeDiagramXml = "";

    function setEditorStatus(msg) {
        if (statusLabel) {
            statusLabel.textContent = msg;
        }
    }

    async function openDrawioEditor(diagramKey, diagramTitle) {
        if (!modal || !iframe) return;
        activeDiagramKey = diagramKey;
        if (titleLabel) {
            titleLabel.textContent = "Editing: " + diagramTitle + " (diagrams.net)";
        }
        setEditorStatus("Loading diagram XML...");
        modal.classList.add("open");

        try {
            const resp = await fetch("/se-hub/drawio/xml/" + encodeURIComponent(diagramKey), {
                cache: "no-store",
            });
            const data = await resp.json();
            if (!resp.ok || data.status !== "success") {
                setEditorStatus(data.message || "Unable to load diagram XML.");
                return;
            }
            activeDiagramXml = data.xml;
            iframe.src = "https://embed.diagrams.net/?embed=1&ui=kennedy&spin=1&proto=json&libraries=1";
            setEditorStatus("Connecting to diagrams.net editor...");
        } catch (err) {
            setEditorStatus("Failed to load diagram XML from server.");
        }
    }

    function closeDrawioEditor() {
        if (!modal || !iframe) return;
        modal.classList.remove("open");
        iframe.src = "about:blank";
        activeDiagramKey = null;
        activeDiagramXml = "";
    }

    document.addEventListener("click", function (event) {
        const trigger = event.target.closest("[data-open-drawio]");
        if (!trigger) return;
        const key = trigger.getAttribute("data-open-drawio");
        const title = trigger.getAttribute("data-diagram-title") || key;
        openDrawioEditor(key, title);
    });

    if (closeBtn) {
        closeBtn.addEventListener("click", closeDrawioEditor);
    }

    window.addEventListener("message", async function (event) {
        if (!iframe || event.source !== iframe.contentWindow) return;
        let msg;
        try {
            msg = typeof event.data === "string" ? JSON.parse(event.data) : event.data;
        } catch (e) {
            return;
        }
        if (!msg || !msg.event) return;

        if (msg.event === "init") {
            setEditorStatus("Editor ready. Click Save inside Draw.io to persist to diagrams/.");
            iframe.contentWindow.postMessage(
                JSON.stringify({
                    action: "load",
                    autosave: 0,
                    xml: activeDiagramXml,
                }),
                "*"
            );
        } else if (msg.event === "save") {
            activeDiagramXml = msg.xml || activeDiagramXml;
            setEditorStatus("Saving diagram to diagrams/ folder...");
            iframe.contentWindow.postMessage(
                JSON.stringify({ action: "export", format: "svg" }),
                "*"
            );
            try {
                const saveResp = await fetch("/se-hub/drawio/save", {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRF-Token": getCsrfToken(),
                    },
                    body: JSON.stringify({
                        diagram_key: activeDiagramKey,
                        xml: activeDiagramXml,
                    }),
                });
                const resData = await saveResp.json();
                setEditorStatus(resData.message || "Saved.");
            } catch (err) {
                setEditorStatus("Error saving diagram to server.");
            }
        } else if (msg.event === "export" && msg.format === "svg" && msg.data) {
            try {
                let svgText = msg.data;
                if (svgText.startsWith("data:image/svg+xml;base64,")) {
                    svgText = atob(svgText.split(",", 2)[1]);
                }
                await fetch("/se-hub/drawio/save", {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRF-Token": getCsrfToken(),
                    },
                    body: JSON.stringify({
                        diagram_key: activeDiagramKey,
                        xml: activeDiagramXml,
                        svg: svgText,
                    }),
                });
            } catch (err) {
                // Best-effort SVG export persistence
            }
        } else if (msg.event === "exit") {
            closeDrawioEditor();
            window.location.reload();
        }
    });
})();
