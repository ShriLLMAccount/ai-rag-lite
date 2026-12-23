(() => {
  "use strict";

  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const csrfToken = csrfMeta ? csrfMeta.content : "";

  async function apiFetch(url, options) {
    const response = await fetch(url, options);
    if (response.status === 401) window.location.assign("/login");
    return response;
  }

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
    header.appendChild(makeEl("button", "icon-btn copy", "Copy"));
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
    const diagnostic = document.getElementById("diagnostic");
    const notice = document.getElementById("diagnostic-status");
    let settingsVersion = 0;
    settingsForm.addEventListener("input", () => {
      settingsVersion++;
      diagnostic.disabled = true;
      notice.textContent = "Save changes before testing.";
    });
    diagnostic.addEventListener("click", async () => {
      const version = settingsVersion;
      diagnostic.disabled = true;
      const provider = document.getElementById("provider-select").value;
      const send = fields => requestData("/api/inference/diagnostic", {
        method: "POST", headers: headers(true), body: JSON.stringify({provider, ...fields}),
      });
      try {
        const preview = await send({prepare: true});
        if (version !== settingsVersion) return;
        const warning = preview.external ? "External request. This can consume quota." : "Local test only.";
        if (!confirm([warning, provider + " · " + preview.model, preview.instruction, preview.prompt,
                      "32 output tokens. No history or documents. Run once?"].join("\n"))) {
          notice.textContent = "Cancelled before generation.";
          return;
        }
        notice.textContent = "Testing…";
        const result = await send({confirmed: true, preview_id: preview.preview_id});
        notice.textContent = provider + " · " + preview.model + " — " + result.message;
      } catch (error) { notice.textContent = error.message; }
      finally { if (version === settingsVersion) diagnostic.disabled = false; }
    });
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
        const resp = await apiFetch("/api/settings", {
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
        notice.textContent = "Connectivity unverified.";
        diagnostic.disabled = false;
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
    if (previewBtn) previewBtn.disabled = true;
    if (previewConfirm) previewConfirm.dataset.previewId = "";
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

  const byId = id => document.getElementById(id);
  document.querySelectorAll(".browse").forEach(form => {
    const field = form.querySelector("input[type=search]");
    form.querySelector(".clear-filter")?.addEventListener("click", () => {
      field.value = "";
      form.requestSubmit();
    });
    form.addEventListener("submit", () => {
      form.querySelector(".pager span").textContent = "Loading…";
    });
  });

  async function requestData(url, options) {
    const response = await apiFetch(url, options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Request failed.");
    return data;
  }

  function bindRename(button) {
    button.addEventListener("click", async () => {
      const title = prompt("Conversation title", button.previousElementSibling.textContent);
      if (title === null) return;
      try {
        await requestData("/api/conversations/" + button.dataset.id, {
          method: "PATCH", headers: headers(true), body: JSON.stringify({title}),
        });
        window.location.reload();
      } catch (error) { showGlobalError(error.message); }
    });
  }
  document.querySelectorAll(".rename").forEach(bindRename);

  const inspection = byId("inspection");
  let inspectionId;
  let inspectionPage;
  let inspectionEpoch = 0;
  async function inspect(page) {
    const epoch = ++inspectionEpoch;
    const body = byId("file-text");
    byId("purge").disabled = byId("file-prev").disabled = byId("file-next").disabled = true;
    byId("file-meta").textContent = "";
    byId("file-title").textContent = "Document";
    body.textContent = "Loading…";
    if (!inspection.open) inspection.showModal();
    try {
      const data = await requestData("/api/documents/" + inspectionId + "?page=" + page);
      if (epoch !== inspectionEpoch || !inspection.open) return;
      inspectionPage = page;
      byId("purge").disabled = false;
      const doc = data.document;
      byId("file-title").textContent = doc.title + " · #" + doc.id;
      byId("file-meta").textContent = [doc.original_name, doc.byte_size + " bytes",
        doc.created_at, doc.chunk_count + " chunks", "Page " + page].join(" · ");
      body.textContent = data.text;
      body.scrollTop = 0;
      byId("file-prev").disabled = page === 1;
      byId("file-next").disabled = !data.has_more;
    } catch (error) {
      if (epoch === inspectionEpoch) body.textContent = error.message;
    }
  }
  document.querySelectorAll(".inspect").forEach(button => {
    button.addEventListener("click", () => {
      inspectionId = button.dataset.id;
      inspect(1);
    });
  });
  byId("file-prev").addEventListener("click", () => inspect(inspectionPage - 1));
  byId("file-next").addEventListener("click", () => inspect(inspectionPage + 1));

  messagesContainer.scrollTop = messagesContainer.scrollHeight;
  byId("latest").addEventListener("click", () => {
    messagesContainer.scrollTop = messagesContainer.scrollHeight;
  });
  messagesContainer.addEventListener("click", async event => {
    const button = event.target.closest(".copy");
    if (!button) return;
    try {
      await navigator.clipboard.writeText(button.closest("article").querySelector(".message-body").textContent);
      button.textContent = "Copied";
      setTimeout(() => { button.textContent = "Copy"; }, 1500);
    } catch {
      showGlobalError("Clipboard unavailable. Select and copy the text manually.");
    }
  });
  const older = byId("older");
  older?.addEventListener("click", async () => {
    if (older.disabled) return;
    older.disabled = true;
    older.textContent = "Loading…";
    try {
      const data = await requestData("/api/conversations/" + activeConvId + "?before=" + older.dataset.before);
      const fragment = document.createDocumentFragment();
      for (const msg of data.messages) appendMessage(fragment, msg);
      const notice = older.parentElement;
      const anchor = notice.nextElementSibling;
      const top = anchor.getBoundingClientRect().top;
      notice.after(fragment);
      if (!data.omitted_messages) notice.remove();
      else {
        older.dataset.before = data.messages[0].id;
        older.nextElementSibling.textContent = data.omitted_messages + " older messages";
      }
      messagesContainer.scrollTop += anchor.getBoundingClientRect().top - top;
    } catch (error) { showGlobalError(error.message); }
    finally {
      older.disabled = false;
      older.textContent = "Load older messages";
    }
  });

  const newConvBtn = document.getElementById("new-conv-btn");
  if (newConvBtn) {
    newConvBtn.addEventListener("click", async () => {
      if (newConvBtn.disabled) return;
      newConvBtn.disabled = true;
      invalidatePendingPreview();
      showGlobalError("");
      try {
        const resp = await apiFetch("/api/conversations", {
          method: "POST",
          headers: headers(true),
          body: JSON.stringify({ title: "New conversation" }),
        });
        const data = await resp.json();
        if (!resp.ok) {
          newConvBtn.disabled = false;
          showGlobalError(data.error || "Could not create conversation.");
          return;
        }
        window.location.href = `/?conversation_id=${encodeURIComponent(data.conversation.id)}`;
      } catch (_err) {
        newConvBtn.disabled = false;
        showGlobalError("Network error while creating conversation.");
      }
    });
  }

  function bindChatDelete(btn) {
    btn.addEventListener("click", async () => {
      const id = btn.dataset.convId;
      if (!confirm("Delete this conversation?")) return;
      invalidatePendingPreview();
      try {
        const resp = await apiFetch(`/api/conversations/${encodeURIComponent(id)}`, {
          method: "DELETE",
          headers: headers(false),
        });
        if (!resp.ok) {
          const data = await resp.json();
          showGlobalError(data.error || "Failed to delete conversation.");
          return;
        }
        if (Number(id) === activeConvId) window.location.href = "/";
        else window.location.reload();
      } catch (_err) {
        showGlobalError("Network error while deleting conversation.");
      }
    });
  }
  document.querySelectorAll(".delete-conv-btn").forEach(bindChatDelete);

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
        const resp = await apiFetch("/api/documents", {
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

  async function removeDocument(id, purge) {
    const notice = purge
      ? "Delete document #" + id + " and remove all linked source cards (excerpts and metadata) across conversations? Questions and generated answers remain. This cannot guarantee forensic erasure."
      : "Delete document #" + id + " and remove it from the search index? Previously saved conversation excerpts and generated answers may remain in history. To remove linked excerpts too, cancel and open the document title.";
    if (!confirm(notice)) return;
    invalidatePendingPreview();
    try {
      await requestData("/api/documents/" + id, {
        method: "DELETE", headers: headers(true),
        body: JSON.stringify({purge_excerpts: purge, confirmed: purge}),
      });
      window.location.reload();
    } catch (error) {
      if (inspection.open) inspection.close();
      showGlobalError(error.message);
    }
  }
  document.querySelectorAll(".delete-doc-btn").forEach(btn => {
    btn.addEventListener("click", () => removeDocument(btn.dataset.docId, false));
  });
  byId("purge").addEventListener("click", () => removeDocument(inspectionId, true));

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
      const searchEpoch = stateEpoch;
      searchInFlight = true;
      sendBtn.disabled = true;
      sendBtn.textContent = "Searching...";

      const payload = {
        question,
        conversation_id: activeConvId,
        follow_up: Boolean(byId("follow-up").checked),
        document_id: docScope && docScope.value ? Number(docScope.value) : null,
      };

      try {
        const resp = await apiFetch("/api/search", {
          method: "POST",
          headers: headers(true),
          body: JSON.stringify(payload),
        });
        const data = await resp.json();
        if (searchEpoch !== stateEpoch) return;
        if (!resp.ok) {
          showGlobalError(data.error || "Search failed.");
          return;
        }

        if (data.conversation) {
          const firstChat = !activeConvId;
          activeConvId = data.conversation.id;
          if (window.history) {
            const address = new URL(window.location.href);
            address.searchParams.set("conversation_id", activeConvId);
            window.history.replaceState(null, "", address);
            const link = document.querySelector(".nav-item.active a");
            if (link) link.textContent = data.conversation.title;
            if (firstChat) {
              const row = makeEl("li", "nav-item active");
              const chat = makeEl("a", "nav-link", data.conversation.title);
              chat.href = address.href;
              row.appendChild(chat);
              const rename = makeEl("button", "icon-btn rename", "Edit");
              rename.dataset.id = activeConvId;
              bindRename(rename);
              row.appendChild(rename);
              const remove = makeEl("button", "icon-btn delete-conv-btn", "×");
              remove.dataset.convId = activeConvId;
              remove.setAttribute("aria-label", "Delete conversation");
              bindChatDelete(remove);
              row.appendChild(remove);
              byId("chat-page").textContent = "1 found · 1/1";
              byId("conv-list").replaceChildren(row);
              byId("chat-count").textContent = "1";
              document.querySelectorAll(".browse").forEach(form => {
                const hidden = makeEl("input");
                hidden.type = "hidden";
                hidden.name = "conversation_id";
                hidden.value = activeConvId;
                form.appendChild(hidden);
              });
            }
          }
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

        byId("follow-up").checked = false;
        if (questionInput.value.trim() === question) questionInput.value = "";

        if (data.sources && data.sources.length > 0) {
          pendingInference = {
            question,
            previous_id: data.previous_id,
            conversation_id: activeConvId,
            provider: activeProvider,
            chunk_ids: data.sources.map((s) => s.chunk_id),
          };
          pendingSummary.textContent = `Optional: generate an AI answer using ${data.sources.length} retrieved excerpt(s) with provider "${activeProvider}".`;
          if (previewBtn) previewBtn.disabled = false;
          if (data.previous_id) pendingSummary.textContent += " Includes the previous question.";
          pendingBar.classList.remove("hidden");
        } else {
          pendingInference = null;
          pendingSummary.textContent = "No supporting excerpts retrieved. AI generation disabled.";
          if (previewBtn) previewBtn.disabled = true;
          pendingBar.classList.remove("hidden");
        }
      } catch (_err) {
        if (searchEpoch === stateEpoch) showGlobalError("Network error during offline search.");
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
        const resp = await apiFetch("/api/inference/preview", {
          method: "POST",
          headers: headers(true),
          signal: activePreviewController.signal,
          body: JSON.stringify(pendingInference),
        });
        const data = await resp.json();
        if (activePreviewRequestId !== reqId) return;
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
        if (p.previous) lines.unshift("Previous question included:", p.previous, "");
        if (p.weak_evidence) lines.unshift("Limited keyword overlap. Review relevance before confirming.", "");
        if (p.dropped_sources > 0) {
          lines.push(`(${p.dropped_sources} previously selected excerpt(s) were deleted and excluded.)\n`);
        }
        if (p.system_instruction) lines.push("System instructions:", p.system_instruction, "");
        if (p.max_output_tokens) lines.push("Output token limit: " + p.max_output_tokens, "");
        lines.push(p.is_external ? "Excerpts to transmit:" : "Local excerpts:");
        for (const ex of p.excerpts) {
          lines.push(`\n[${ex.source_label}]\n${ex.excerpt}`);
        }
        previewBody.textContent = lines.join("\n");
        previewConfirm.dataset.previewId = p.preview_id || "";
        previewConfirm.dataset.requestId = makeRequestId();
        previewDialog.showModal();
      } catch (err) {
        if (activePreviewRequestId !== reqId || (err && err.name === "AbortError")) return;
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
        const resp = await apiFetch("/api/inference/confirm", {
          method: "POST",
          headers: headers(true),
          body: JSON.stringify(payload),
        });
        const data = await resp.json();
        if (stateEpoch !== reqEpoch) return;
        previewDialog.close();
        previewConfirm.dataset.previewId = "";
        if (!resp.ok) {
          showGlobalError(data.error || "Inference request failed.");
          if (data.message_id) appendMessage(messagesContainer, {
            role: "assistant",
            mode: "error",
            content: data.error || "Inference request failed.",
          });
          return;
        }
        appendMessage(messagesContainer, {
          role: "assistant",
          mode: "ai_answer",
          content: data.content,
          provider: data.provider,
          model: data.model,
          sources: data.sources,
        });
        pendingBar.classList.add("hidden");
        pendingInference = null;
      } catch (_err) {
        if (stateEpoch !== reqEpoch) return;
        previewDialog.close();
        previewConfirm.dataset.previewId = "";
        showGlobalError("Network error during inference request.");
      } finally {
        inferInFlight = false;
        previewConfirm.disabled = false;
        previewConfirm.textContent = "Confirm & Generate";
        if (previewCancel) previewCancel.disabled = false;
      }
    });
  }
})();
