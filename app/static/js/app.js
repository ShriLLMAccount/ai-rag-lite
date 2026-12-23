(() => {
  "use strict";

  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const csrfToken = csrfMeta ? csrfMeta.content : "";

  function headers(isJson) {
    const h = { "X-CSRF-Token": csrfToken };
    if (isJson) h["Content-Type"] = "application/json";
    return h;
  }

  function showGlobalError(msg) {
    const el = document.getElementById("global-error");
    if (!el) return;
    if (!msg) {
      el.textContent = "";
      el.classList.add("hidden");
      return;
    }
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  function makeEl(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  }

  function appendMessage(container, { role, mode, content, provider, model, sources }) {
    const empty = document.getElementById("empty-state");
    if (empty) empty.remove();

    const article = makeEl("article", `message message-${role} message-mode-${mode}`);
    const header = makeEl("div", "message-header");
    let roleLabel = "You";
    if (role !== "user") {
      if (mode === "offline_search") roleLabel = "Offline search";
      else if (mode === "ai_answer") roleLabel = "AI answer";
      else roleLabel = "Error";
    }
    header.appendChild(makeEl("span", "role-label", roleLabel));

    if (mode === "offline_search") {
      header.appendChild(makeEl("span", "mode-tag tag-offline", "Local FTS5"));
    } else if (mode === "ai_answer") {
      const label = model ? `${provider} · ${model}` : provider;
      header.appendChild(makeEl("span", "mode-tag tag-ai", label));
    } else if (mode === "error") {
      header.appendChild(makeEl("span", "mode-tag tag-error", "Failed"));
    }

    article.appendChild(header);
    article.appendChild(makeEl("div", "message-body", content));

    if (Array.isArray(sources) && sources.length > 0) {
      const details = makeEl("details", "sources-details");
      details.open = true;
      details.appendChild(makeEl("summary", "", `Sources (${sources.length})`));
      const ul = makeEl("ul", "source-list");
      for (const src of sources) {
        const li = makeEl("li", "source-card");
        const head = makeEl("div", "source-head");
        head.appendChild(makeEl("strong", "source-label", `[${src.source_label}]`));
        head.appendChild(makeEl("span", "", `${src.document_title} (chunk ${src.chunk_index + 1})`));
        li.appendChild(head);
        li.appendChild(makeEl("p", "source-excerpt", src.excerpt));
        ul.appendChild(li);
      }
      details.appendChild(ul);
      article.appendChild(details);
    }

    container.appendChild(article);
    container.scrollTop = container.scrollHeight;
  }

  // Settings page handler
  const settingsForm = document.getElementById("settings-form");
  if (settingsForm) {
    settingsForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const status = document.getElementById("settings-status");
      const btn = document.getElementById("save-settings-btn");
      btn.disabled = true;
      status.className = "status-msg";
      status.textContent = "Saving...";
      try {
        const payload = {
          provider: document.getElementById("provider-select").value,
          external_inference_enabled: document.getElementById("external-enabled").checked,
          top_k: Number(document.getElementById("top-k-input").value),
          max_output_tokens: Number(document.getElementById("max-tokens-input").value),
          theme: document.getElementById("theme-select").value,
        };
        const resp = await fetch("/api/settings", {
          method: "POST",
          headers: headers(true),
          body: JSON.stringify(payload),
        });
        const data = await resp.json();
        if (!resp.ok) {
          status.className = "status-msg err";
          status.textContent = data.error || "Failed to save settings.";
          return;
        }
        document.documentElement.setAttribute("data-theme", payload.theme);
        status.className = "status-msg ok";
        status.textContent = "Settings saved.";
      } catch (_err) {
        status.className = "status-msg err";
        status.textContent = "Network error while saving settings.";
      } finally {
        btn.disabled = false;
      }
    });
    return;
  }

  // Workspace handlers
  const messagesContainer = document.getElementById("messages-container");
  if (!messagesContainer) return;

  let activeConvId = messagesContainer.dataset.convId ? Number(messagesContainer.dataset.convId) : null;
  const activeProvider = messagesContainer.dataset.provider || "mock";
  let pendingInference = null;
  let displayedPreview = null;
  let activePreviewController = null;
  let activePreviewRequestId = 0;
  let stateEpoch = 0;
  let searchInFlight = false;
  let inferInFlight = false;

  function invalidatePendingPreview() {
    stateEpoch++;
    activePreviewRequestId++;
    if (activePreviewController) {
      activePreviewController.abort();
      activePreviewController = null;
    }
    pendingInference = null;
    displayedPreview = null;
    const bar = document.getElementById("pending-action-bar");
    if (bar) bar.classList.add("hidden");
    const dialog = document.getElementById("preview-dialog");
    if (dialog && typeof dialog.close === "function" && dialog.open) {
      dialog.close();
    }
  }

  const docScopeSelect = document.getElementById("doc-scope-select");
  if (docScopeSelect) {
    docScopeSelect.addEventListener("change", () => {
      invalidatePendingPreview();
    });
  }

  const newConvBtn = document.getElementById("new-conv-btn");
  if (newConvBtn) {
    newConvBtn.addEventListener("click", async () => {
      invalidatePendingPreview();
      showGlobalError("");
      try {
        const resp = await fetch("/api/conversations", {
          method: "POST",
          headers: headers(true),
          body: JSON.stringify({ title: "New conversation" }),
        });
        const data = await resp.json();
        if (!resp.ok) {
          showGlobalError(data.error || "Could not create conversation.");
          return;
        }
        window.location.href = `/?conversation_id=${encodeURIComponent(data.conversation.id)}`;
      } catch (_err) {
        showGlobalError("Network error while creating conversation.");
      }
    });
  }

  document.querySelectorAll(".delete-conv-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      invalidatePendingPreview();
      const id = btn.dataset.convId;
      if (!confirm("Delete this conversation?")) return;
      try {
        const resp = await fetch(`/api/conversations/${encodeURIComponent(id)}`, {
          method: "DELETE",
          headers: headers(false),
        });
        if (!resp.ok) {
          const data = await resp.json();
          showGlobalError(data.error || "Failed to delete conversation.");
          return;
        }
        window.location.href = "/";
      } catch (_err) {
        showGlobalError("Network error while deleting conversation.");
      }
    });
  });

  const uploadForm = document.getElementById("upload-form");
  if (uploadForm) {
    uploadForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fileInput = document.getElementById("doc-file");
      const status = document.getElementById("upload-status");
      const btn = document.getElementById("upload-btn");
      if (!fileInput.files || fileInput.files.length === 0) return;

      invalidatePendingPreview();
      btn.disabled = true;
      status.className = "status-msg";
      status.textContent = "Uploading...";
      const formData = new FormData();
      formData.append("file", fileInput.files[0]);

      try {
        const resp = await fetch("/api/documents", {
          method: "POST",
          headers: headers(false),
          body: formData,
        });
        const data = await resp.json();
        if (!resp.ok) {
          status.className = "status-msg err";
          status.textContent = data.error || "Upload failed.";
          return;
        }
        status.className = "status-msg ok";
        status.textContent = `Uploaded "${data.document.title}" (${data.document.chunk_count} chunks).`;
        window.location.reload();
      } catch (_err) {
        status.className = "status-msg err";
        status.textContent = "Network error during upload.";
      } finally {
        btn.disabled = false;
      }
    });
  }

  document.querySelectorAll(".delete-doc-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      invalidatePendingPreview();
      const id = btn.dataset.docId;
      if (!confirm("Delete this document and remove it from the search index?\n\nNote: Previously saved conversation excerpts and generated answers referencing this document may remain in your conversation history.")) return;
      try {
        const resp = await fetch(`/api/documents/${encodeURIComponent(id)}`, {
          method: "DELETE",
          headers: headers(false),
        });
        if (!resp.ok) {
          const data = await resp.json();
          showGlobalError(data.error || "Failed to delete document.");
          return;
        }
        window.location.reload();
      } catch (_err) {
        showGlobalError("Network error while deleting document.");
      }
    });
  });

  const pendingBar = document.getElementById("pending-action-bar");
  const pendingSummary = document.getElementById("pending-summary");
  const previewBtn = document.getElementById("preview-ai-btn");
  const previewDialog = document.getElementById("preview-dialog");
  const previewBody = document.getElementById("preview-body");
  const previewNote = document.getElementById("preview-privacy-note");
  const previewCancel = document.getElementById("preview-cancel-btn");
  const previewConfirm = document.getElementById("preview-confirm-btn");

  const questionForm = document.getElementById("question-form");
  const questionInput = document.getElementById("question-input");
  const sendBtn = document.getElementById("send-btn");
  const docScope = document.getElementById("doc-scope-select");

  if (questionForm) {
    questionForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (searchInFlight) return;
      const question = questionInput.value.trim();
      if (!question) return;

      invalidatePendingPreview();
      showGlobalError("");
      searchInFlight = true;
      sendBtn.disabled = true;
      sendBtn.textContent = "Searching...";

      const payload = {
        question,
        conversation_id: activeConvId,
        document_id: docScope && docScope.value ? Number(docScope.value) : null,
      };

      try {
        const resp = await fetch("/api/search", {
          method: "POST",
          headers: headers(true),
          body: JSON.stringify(payload),
        });
        const data = await resp.json();
        if (!resp.ok) {
          showGlobalError(data.error || "Search failed.");
          return;
        }

        if (data.conversation) {
          activeConvId = data.conversation.id;
          messagesContainer.dataset.convId = String(activeConvId);
          const titleEl = document.getElementById("active-conv-title");
          if (titleEl) titleEl.textContent = data.conversation.title;
        }

        appendMessage(messagesContainer, { role: "user", mode: "question", content: question });
        appendMessage(messagesContainer, {
          role: "assistant",
          mode: "offline_search",
          content: data.content,
          sources: data.sources,
        });

        questionInput.value = "";

        if (data.sources && data.sources.length > 0) {
          pendingInference = {
            question,
            conversation_id: activeConvId,
            provider: activeProvider,
            chunk_ids: data.sources.map((s) => s.chunk_id),
          };
          pendingSummary.textContent = `Optional: generate an AI answer using ${data.sources.length} retrieved excerpt(s) with provider "${activeProvider}".`;
          if (previewBtn) previewBtn.disabled = false;
          pendingBar.classList.remove("hidden");
        } else {
          pendingInference = null;
          pendingSummary.textContent = "No supporting excerpts retrieved. AI generation disabled.";
          if (previewBtn) previewBtn.disabled = true;
          pendingBar.classList.remove("hidden");
        }
      } catch (_err) {
        showGlobalError("Network error during offline search.");
      } finally {
        searchInFlight = false;
        sendBtn.disabled = false;
        sendBtn.textContent = "Search";
      }
    });
  }

  function makeRequestId() {
    if (window.crypto && window.crypto.randomUUID) return window.crypto.randomUUID();
    return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  }

  if (previewBtn && previewDialog) {
    previewBtn.addEventListener("click", async () => {
      if (!pendingInference || !pendingInference.chunk_ids || pendingInference.chunk_ids.length === 0) {
        showGlobalError("No supporting excerpts found for query.");
        return;
      }
      showGlobalError("");
      previewBtn.disabled = true;
      if (activePreviewController) {
        activePreviewController.abort();
      }
      activePreviewController = new AbortController();
      const reqId = ++activePreviewRequestId;

      try {
        const resp = await fetch("/api/inference/preview", {
          method: "POST",
          headers: headers(true),
          signal: activePreviewController.signal,
          body: JSON.stringify(pendingInference),
        });
        if (activePreviewRequestId !== reqId) return;
        const data = await resp.json();
        if (!resp.ok) {
          showGlobalError(data.error || "Cannot preview inference request.");
          return;
        }
        const p = data.preview;
        if (!p.excerpts || p.excerpts.length === 0) {
          showGlobalError("No supporting excerpts found for query.");
          return;
        }
        previewNote.textContent = p.is_external
          ? `EXTERNAL TRANSMISSION WARNING: Clicking Confirm will send this question and ${p.excerpts.length} excerpt(s) (${p.evidence_char_count} chars) to ${p.provider_display_name} (${p.model}). Do not send private or confidential data.`
          : `Local provider "${p.provider_display_name}" (${p.model}) — no external network call will be made.`;

        const lines = [`Question:\n${p.question}`, ""];
        if (p.dropped_sources > 0) {
          lines.push(`(${p.dropped_sources} previously selected excerpt(s) were deleted and excluded.)\n`);
        }
        lines.push("Excerpts to transmit:");
        for (const ex of p.excerpts) {
          lines.push(`\n[${ex.source_label}]\n${ex.excerpt}`);
        }
        previewBody.textContent = lines.join("\n");
        previewConfirm.dataset.previewId = p.preview_id || "";
        previewConfirm.dataset.requestId = makeRequestId();
        previewDialog.showModal();
      } catch (err) {
        if (err && err.name === "AbortError") return;
        showGlobalError("Network error while building preview.");
      } finally {
        if (activePreviewRequestId === reqId) {
          previewBtn.disabled = false;
        }
      }
    });

    previewDialog.addEventListener("cancel", (e) => {
      if (inferInFlight) {
        e.preventDefault();
        return;
      }
      previewConfirm.dataset.previewId = "";
    });

    previewCancel.addEventListener("click", () => {
      if (inferInFlight) return;
      previewConfirm.dataset.previewId = "";
      previewDialog.close();
    });

    previewConfirm.addEventListener("click", async () => {
      if (!pendingInference || !pendingInference.chunk_ids || pendingInference.chunk_ids.length === 0 || inferInFlight) return;
      const previewId = previewConfirm.dataset.previewId || "";
      if (!previewId) {
        showGlobalError("Preview has expired or is missing. Please preview again.");
        previewDialog.close();
        return;
      }
      const reqEpoch = ++stateEpoch;
      const reqConvId = activeConvId;
      inferInFlight = true;
      previewConfirm.disabled = true;
      previewConfirm.textContent = "Generating...";
      if (previewCancel) previewCancel.disabled = true;
      showGlobalError("");

      const payload = {
        preview_id: previewId,
        provider: pendingInference.provider,
        confirmed: true,
        request_id: previewConfirm.dataset.requestId || makeRequestId(),
      };

      try {
        const resp = await fetch("/api/inference/confirm", {
          method: "POST",
          headers: headers(true),
          body: JSON.stringify(payload),
        });
        const data = await resp.json();
        if (previewDialog.open) {
          previewDialog.close();
        }
        if (!resp.ok) {
          if (stateEpoch === reqEpoch || activeConvId === reqConvId) {
            showGlobalError(data.error || "Inference request failed.");
          }
          if (activeConvId === reqConvId) {
            appendMessage(messagesContainer, {
              role: "assistant",
              mode: "error",
              content: data.error || "Inference request failed.",
            });
          }
          return;
        }
        if (activeConvId === reqConvId) {
          appendMessage(messagesContainer, {
            role: "assistant",
            mode: "ai_answer",
            content: data.content,
            provider: data.provider,
            model: data.model,
            sources: data.sources,
          });
        }
        if (stateEpoch === reqEpoch) {
          pendingBar.classList.add("hidden");
          pendingInference = null;
        }
      } catch (_err) {
        if (previewDialog.open) {
          previewDialog.close();
        }
        if (stateEpoch === reqEpoch || activeConvId === reqConvId) {
          showGlobalError("Network error during inference request.");
        }
      } finally {
        inferInFlight = false;
        previewConfirm.disabled = false;
        previewConfirm.textContent = "Confirm & Generate";
        if (previewCancel) previewCancel.disabled = false;
      }
    });
  }
})();
